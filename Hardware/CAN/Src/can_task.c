#include "stm32f4xx_hal.h"          
#include "FreeRTOS.h"
#include "task.h"
#include "queue.h"
#include "usart_task.h"
#include "uart_proto.h"
#include "bsp_can.h"
#include "can_task.h"
#include "string.h"
#include "cmsis_os2.h"

extern QueueHandle_t g_cantx_queue;
extern QueueHandle_t g_canrx_queue;
extern QueueHandle_t g_cmd_queue;
extern CAN_HandleTypeDef hcan1;

TaskHandle_t g_can_task;

volatile uint32_t g_hb_can;

/*将消息发送给MCU2*/
static void can_send_req(const can_tx_req_t *r)
{
	CAN_TxHeaderTypeDef hdr = {0};
	uint8_t d[8] = {0};
	uint32_t mb;
	
	hdr.StdId = r->can_id;
	hdr.IDE = CAN_ID_STD;
	hdr.DLC = 8;                  
	
	hdr.RTR = CAN_RTR_DATA;    
	d[0] = 0x00;
	d[1] = r->seq;
	d[2] = r->cmd; 
	d[3] = r->len;
	memcpy(&d[4], r->data, r->len);
	HAL_CAN_AddTxMessage(&hcan1, &hdr, d,&mb);
}

static void can_dispatch(const can_rx_msg_t *rx)
{
	proto_frame_t evt;
	if(rx->dlc < 3 || rx->data[0] != 0x01) return;
	evt.cmd =  PROTO_CMD_EVT_CAN;
	evt.len = 3;
	evt.data[0] = rx->data[0];	//type
	evt.data[1] = rx->data[1];  //seq
	evt.data[2] = rx->data[2]; //err
	if(xQueueSend(g_cmd_queue, &evt, 0) != pdPASS) g_stats.cmd_q_drop++;
}

void vCAN_Task(void *pvParameters)
{   
	can_tx_req_t req;
	can_rx_msg_t rx;
	
	while(1)
	{
		g_hb_can = HAL_GetTick();
		if(xQueueReceive(g_cantx_queue, &req, 0) == pdPASS)
		{
			can_send_req(&req);
		}        
		
		if(xQueueReceive(g_canrx_queue, &rx, pdMS_TO_TICKS(10)) == pdPASS)
		{
			can_dispatch(&rx);
		}
	}
}

void vCANTask_Creat(void)
{
	const osThreadAttr_t a = {
		.name = "can_task",
		.stack_size = 256 * 4,
		.priority = osPriorityAboveNormal2,
	};
	g_can_task = (TaskHandle_t)osThreadNew(vCAN_Task, NULL, &a);
}
