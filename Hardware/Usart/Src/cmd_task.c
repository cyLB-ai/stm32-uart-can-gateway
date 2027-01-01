#include "stm32f4xx_hal.h"                  
#include "FreeRTOS.h"
#include "task.h"
#include "stdio.h"
#include "main.h"
#include "cmd_task.h"
#include "uart_proto.h"
#include "queue.h"
#include "string.h"
#include "bsp_usart.h"
#include "cmsis_os2.h"
#include "semphr.h"
#include "can_task.h"
#include "route.h"

extern QueueHandle_t g_tx_queue;
extern QueueHandle_t g_cmd_queue;
extern QueueHandle_t g_cantx_queue;
extern UART_HandleTypeDef huart1;
extern SemaphoreHandle_t xUartTxSemaphore;

TaskHandle_t g_cmd_task, g_tx_task;
extern TaskHandle_t usartRx_task;
extern TaskHandle_t g_can_task;

volatile uint32_t g_hb_tx;
volatile uint32_t g_hb_cmd;

/* LED 为低电平点亮。换一块高电平点亮的板子，只需改这两行，
 * 下面的业务逻辑不用动 —— 硬件极性不该散落在各个 case 分支里。 */
#define LED_ON_LEVEL    GPIO_PIN_RESET
#define LED_OFF_LEVEL   GPIO_PIN_SET
#define TXN_MAX 8
#define FW_VERSION  "GW-V1.0"

typedef void (*cli_handler_fn)(uint8_t seq, const char *args);

static txn_t g_txn[TXN_MAX];


//命令应答处理
static void cmd_reply(uint8_t src_cmd, uint8_t err, const uint8_t *payload, uint8_t plen, uint8_t seq)
{
    tx_msg_t msg;
    uint8_t  ack[3u + PROTO_DATA_MAX];
    uint16_t n;

    if (plen > (PROTO_DATA_MAX - 3u)) {
        plen = (uint8_t)(PROTO_DATA_MAX - 3u);
    }

    ack[0] = src_cmd;
    ack[1] = err;
		ack[2] = seq;
		if (plen > 0u) {
       memcpy(&ack[3], payload, plen);
		}
   
    n = proto_build_frame(msg.data, sizeof(msg.data), PROTO_CMD_ACK, ack, (uint8_t)(3u + plen));
    msg.len = n;                      
    if(n == 0u) {
        return;
    }
    /* 隐患8-修复：发送队列满时不再静默丢弃，计入统计供 STAT 上报 */
    if(xQueueSend(g_tx_queue, &msg, 0u) != pdPASS)
    {
        g_stats.tx_q_drop++;
    }
}

//显示固件版本
static void cmd_version(uint8_t src_cmd)
{
	cmd_reply(src_cmd, PROTO_OK, (const uint8_t*)FW_VERSION, strlen(FW_VERSION), 0);
}

//控制LED
static void cmd_led(uint8_t src_cmd, uint8_t *data, uint8_t len)
{
	static GPIO_PinState led_state = LED_OFF_LEVEL;
	uint8_t st;					/* 应答给上位机的灯状态：1 = 亮，0 = 灭 */
	
	if(len < 1)
	{
		cmd_reply(src_cmd, PROTO_ERR_PARAM, NULL, 0, 0);
		return;
	}
	switch(data[0])
	{
		case 0x00:
			if(led_state == LED_OFF_LEVEL)
			{
				cmd_reply(src_cmd, PROTO_OK, (uint8_t*)"LED is already off\n", strlen("LED is already off\n"), 0);
				return;
			}
			HAL_GPIO_WritePin(LED_GPIO_Port, LED_Pin, LED_OFF_LEVEL);
			break;
		case 0x01:
			if(led_state == LED_ON_LEVEL)
			{
				cmd_reply(src_cmd, PROTO_OK, (uint8_t*)"LED is already on", strlen("LED is already on"), 0);
				return;
			}
			HAL_GPIO_WritePin(LED_GPIO_Port, LED_Pin, LED_ON_LEVEL);
			break;
		case 0x02:
			HAL_GPIO_TogglePin(LED_GPIO_Port, LED_Pin);
			break;
		default:
			cmd_reply(src_cmd, PROTO_ERR_PARAM, NULL, 0u, 0);
			return;
	}
	led_state = HAL_GPIO_ReadPin(LED_GPIO_Port, LED_Pin);
	st = (led_state == LED_ON_LEVEL) ? 1u : 0u;
	cmd_reply(src_cmd, PROTO_OK, &st, 1u, 0);
}

static void cmd_stat(uint8_t src_cmd)
{
	cmd_reply(src_cmd, PROTO_OK, (const uint8_t *)&g_stats, (uint8_t)sizeof(gw_stats_t), 0);
}

/*CLI命令表接口处理*/
#define CLI_FLAG_LAST 0x01u
#define CLI_TEXT_CHUNCK (PROTO_DATA_MAX - 4)

typedef struct
{
	const char *name;
	cli_handler_fn handler;
}cli_cmd_t;

static void cli_help(uint8_t seq, const char *args);
static void cli_task(uint8_t seq, const char *args);
static void cli_stat(uint8_t seq, const char *args);
static void cli_reset(uint8_t seq, const char *args);
static void cli_route(uint8_t seq, const char *args);

cli_cmd_t cli_cmd[] = {
	{"help", cli_help},
	{"task", cli_task},
	{"stat", cli_stat},
	{"reset", cli_reset},
	{"route", cli_route},
};
 
#define CLI_CMD_COUNT (sizeof(cli_cmd)/sizeof(cli_cmd[0]))

static void cli_replay(uint8_t seq, uint8_t err, const char *text)
{
	uint32_t len = strlen(text);
	uint32_t last = 0u;
	uint8_t payload[CLI_TEXT_CHUNCK + 1];
	do
	{
		uint32_t n = len - last;
		if(n > CLI_TEXT_CHUNCK) n = CLI_TEXT_CHUNCK;
		payload[0] = (last + n >= len) ? CLI_FLAG_LAST:0u;
		memcpy(&payload[1], text + last, n);
		cmd_reply(PROTO_CMD_CLI, err, payload, n + 1, seq);
		last += n;
		
	}while(last < len);
}

static void cli_help(uint8_t seq, const char *args)
{
	char context[64];
	(void)args;
	context[0] = '\0';
	
	for(uint8_t i = 0; i < CLI_CMD_COUNT; i++)
	{
		strcat(context, cli_cmd[i].name);
		if(i + 1 < CLI_CMD_COUNT) strcat(context, " ");
	}
	
	cli_replay(seq, PROTO_OK, context);
}

/*task命令与监控表*/
typedef struct
{
    const char *name;
    TaskHandle_t *handle;
} task_mon_t;

static task_mon_t g_task_mon[] =
{
    { "usartRx",  &usartRx_task },
    { "cmd_task", &g_cmd_task },
    { "tx_task",  &g_tx_task },
    { "can_task", &g_can_task},
};

#define TASK_MON_COUNT (sizeof(g_task_mon)/sizeof(g_task_mon[0]))

/*task-任务状态检测*/
static void cli_task(uint8_t seq, const char *args)
{
	(void)args;
	static char context[192];
	uint32_t pos = 0;
	
	for(uint32_t i = 0; i < TASK_MON_COUNT; i++)
	{
		TaskHandle_t h = *g_task_mon[i].handle;
		if(h == NULL) continue;
		pos += (uint32_t)snprintf(context + pos, sizeof(context) - pos,
			"%s prior=%u,free=%uB\n", g_task_mon[i].name, 
			(unsigned)uxTaskPriorityGet(h),
			(unsigned)uxTaskGetStackHighWaterMark(h) * sizeof(StackType_t));
	}
	cli_replay(seq, PROTO_OK, (pos > 0)?context:"no task");
}

/*网关运行统计*/
static void cli_stat(uint8_t seq, const char *args)
{
	(void)args;
	static char context[192];
	snprintf(context, sizeof(context),
        "rx_bytes=%lu drop=%lu ok=%lu err=%lu\n"
        "cmd_drop=%lu tx_drop=%lu tx=%lu\n",
        (unsigned long)g_stats.rx_bytes,
        (unsigned long)g_stats.rx_ring_drop,
        (unsigned long)g_stats.rx_frame_ok,
        (unsigned long)g_stats.rx_frame_err,
        (unsigned long)g_stats.cmd_q_drop,
        (unsigned long)g_stats.tx_q_drop,
        (unsigned long)g_stats.tx_frames);
    cli_replay(seq, PROTO_OK, context);
}

static void cli_reset(uint8_t seq, const char *args)
{
    (void)args;
    memset(&g_stats, 0, sizeof(g_stats));   //清除运行统计状态
    cli_replay(seq, PROTO_OK, "stats cleared");
}

static void cli_route(uint8_t seq, const char *args)
{
	(void)args;
	static char context[192];
	context[0] = '\0';
	uint32_t pos = 0;
	for(uint8_t i = 0; i < route_count(); i++)
	{
		route_t *r = route_at(i);
		pos += (uint32_t)snprintf(context + pos, sizeof(context) - pos,
															"dst=%02X id=%03X name=%s tx=%lu ok=%lu timeout=%lu\n",
															r->dst, (unsigned)r->can_id, r->name,
															(unsigned long)r->tx_cnt,
															(unsigned long)r->ok_cnt,
															(unsigned long)r->timeout_cnt);
	}
	cli_replay(seq, PROTO_OK, context);
}

/*cli任务分配函数*/
static void cmd_cli(proto_frame_t *f)
{
	if(f->len < 2)
	{
		cli_replay(0u, PROTO_ERR_PARAM, "");
		return;
	}
	
	char line[PROTO_DATA_MAX];
	memcpy(line, &f->data[1], f->len - 1);
	line[f->len - 1] = '\0';
	for(uint8_t i = 0; i < CLI_CMD_COUNT; i++)
	{
		if(strcmp(line, cli_cmd[i].name) == 0)
		{
			cli_cmd[i].handler(f->data[0], NULL);
			return;
		}
	}
	
	cli_replay(f->data[0], PROTO_ERR_CMD, "");
}

/*找到空槽位并返回*/
static txn_t* txn_alloc(void)
{
	for(uint8_t i = 0; i < TXN_MAX; i++)
	{
		if(g_txn[i].used == 0) return &g_txn[i];
	}
	return NULL;
}

/*查找seq的目标槽位*/
static txn_t* txn_find(uint8_t seq)
{
	for(uint8_t i = 0; i < TXN_MAX; i++)
	{
		if(g_txn[i].used && g_txn[i].seq == seq) return &g_txn[i];
	}
	return NULL;
}

/*超时判断*/
void gw_txn_tick(void)
{
	for(uint8_t i = 0; i < TXN_MAX; i++)
	{
		txn_t *t = &g_txn[i];
		if(t->used != 1) continue;
		if((int32_t)(HAL_GetTick() - t->deadline) < 0) continue;
		if(t->retry > 0)
		{
			t->retry--;
			t->deadline = HAL_GetTick() + 200;
			if(xQueueSend(g_cantx_queue, &t->req, 0) != pdPASS)
			{
				t->retry++;
				t->deadline = HAL_GetTick() + 10;
			}
			continue;
		}
		t->route->timeout_cnt++;
		t->used = 0;
		cmd_reply(t->src_cmd, PROTO_ERR_TIMOUT, NULL, 0, t->seq);
	}
	
}

//将消息打包给can
static void cmd_forward(const proto_frame_t *f)
{
	if(f->len < 3) 
	{
		cmd_reply(f->cmd, PROTO_ERR_PARAM, NULL, 0, 0);
		return;
	}
	
	/*寻找空的槽位*/
	txn_t* t = txn_alloc();
	if(t == NULL) 
	{
		cmd_reply(f->cmd, PROTO_ERR_BUSY, NULL, 0, f->data[0]);
		return;
	}
	route_t *r = route_find(f->data[1]);
	if(r == NULL)
	{
		cmd_reply(f->cmd, PROTO_ERR_PARAM, NULL, 0u, f->data[0]);
		return;
	}
	t->route = r;
	can_tx_req_t req;
	req.seq = f->data[0];
	req.dst = f->data[1];
	
	
	req.can_id = r->can_id;
	req.cmd = f->data[2];
	req.len = (f->len - 3 > 4)?4 : f->len - 3;
	memcpy(req.data, &f->data[3], req.len);

	t->used = 1;
	t->seq = req.seq;
	t->src_cmd = f->cmd;
	t->retry = 2;
	t->req = req;
	if(xQueueSend(g_cantx_queue, &req, 0) != pdPASS)
	{
		t->used = 0;
		cmd_reply(f->cmd, PROTO_ERR_BUSY, NULL, 0, t->seq);
		return;
	}
	r->tx_cnt++;
	t->deadline = HAL_GetTick() + 200;
}


//其他从设备的应答
static void cmd_can_evt(const proto_frame_t *f)
{
	if(f->len < 3 || f->data[0] != 0x01) return;
	txn_t *t = txn_find(f->data[1]);
	if(t == NULL) return;
	if(t->used != 1) return;
	if(t->seq != f->data[1]) return;
	
	uint8_t src_cmd = t->src_cmd;
	uint8_t err = f->data[2];
	t->used = 0;
	cmd_reply(src_cmd, err, NULL, 0, t->seq);
	if(err == PROTO_OK) t->route->ok_cnt++;
}

/*  任务调度中心 */
static void vCMDTask(void *pvparameters)
{
	proto_frame_t f;
	while(1)
	{
		g_hb_cmd = HAL_GetTick();
		gw_txn_tick();
		if(xQueueReceive(g_cmd_queue, &f, pdMS_TO_TICKS(10)) != pdPASS) continue;
	
	
		if(f.cmd >= PROTO_CMD_EVT_CAN)
		{
			cmd_can_evt(&f);
			continue;
		}
		switch(f.cmd)
		{
			case PROTO_CMD_VER:
				cmd_version(f.cmd);
				break;
			case PROTO_CMD_LED:
				cmd_led(f.cmd, f.data, f.len);
				break;
			case PROTO_CMD_STAT:
				cmd_stat(f.cmd);
				break;
			case PROTO_CMD_CAN:
				cmd_forward(&f);
				break;
			case PROTO_CMD_CLI:
				cmd_cli(&f);
				break;
			default:
				cmd_reply(f.cmd, PROTO_ERR_CMD, NULL, 0, 0);
				break;
		}
	}
}

static void vTxTask(void *pvParameters)
{
	tx_msg_t TxMsg;
	while(1)
	{
		g_hb_tx = HAL_GetTick();
		/* 用超时接收，空闲时也能回到循环顶部刷新心跳，
		 * 否则 portMAX_DELAY 会让任务永久阻塞，看门狗误判为卡死。 */
		if(xQueueReceive(g_tx_queue, &TxMsg, pdMS_TO_TICKS(100)) != pdPASS)
		{
			continue;
		}
		BSP_UART_Send(TxMsg.data, TxMsg.len);
		xSemaphoreTake(xUartTxSemaphore, portMAX_DELAY);
		/* 隐患8-修复：等待 DMA 发送完成信号量后才计数，tx_frames 表示"确实发出去的帧" */
		g_stats.tx_frames++;
	}
}

void CmdTxTask_Creat(void)
{
	const osThreadAttr_t cmd_task = {
		.name = "cmd_task",
		.stack_size = 256 * 4,
		.priority =  osPriorityAboveNormal4,
	};
	g_cmd_task = (TaskHandle_t)osThreadNew(vCMDTask, NULL, &cmd_task);
	
	const osThreadAttr_t tx_task = {
		.name = "tx_task",
		.stack_size = 256 * 4,
		.priority =  osPriorityAboveNormal1,
	};
	g_tx_task = (TaskHandle_t)osThreadNew(vTxTask, NULL, &tx_task);
}
