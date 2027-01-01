#include "FreeRTOS.h"
#include "task.h"
#include "stm32f4xx_hal.h"                
#include "bsp_usart.h"
#include "usart_task.h"
#include "cmsis_os2.h"
#include "queue.h"
#include "uart_proto.h"

extern QueueHandle_t g_cmd_queue;
TaskHandle_t usartRx_task;

volatile uint32_t g_hb_uart;

void vUsartRxTask(void *pvParameters)
{
	static uint8_t frame[UART_RX_DMA_SIZE];
	uint16_t n;
	static parse_state_t pstate;
	
	proto_parser_t p;
	proto_frame_t pf;
	
	proto_init(&p);
	
  BSP_UART_Print("[uart] task ready");
	
	while(1)
	{
		g_hb_uart = HAL_GetTick();
		ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(20));
		proto_check_timeout(&p);
 /* 一次性把缓冲里的数据全部取走，避免多次进出 */
		n = BSP_UART_Read(frame, UART_RX_DMA_SIZE);
		if (n == 0u) {
				continue;
		}
		
		for(uint16_t i = 0; i < n; i++)
		{
			pstate = proto_feed(&p, frame[i], &pf);
			if(pstate == PRASE_OK) 
			{
				g_stats.rx_frame_ok++;
				/* 隐患8-修复：原来 xQueueSend(..., 0) 的返回值被丢弃，
				 * 队列满时帧被静默吞掉。改为判返回值并计数，配合 STAT 命令
				 * 即可在上位机看到"命令队列溢出"这一故障维度。*/
				if(xQueueSend(g_cmd_queue, &pf, 0) != pdPASS)
				{
					g_stats.cmd_q_drop++;
				}
			}
			else if(pstate == PRASE_ERR)
			{
				/* CRC/长度/EOF 不通过的帧在此计数，用于区分"线路干扰"与"队列拥塞" */
				g_stats.rx_frame_err++;
			}
		}
		 
	}
}

void UsartRxTask_Create(void)
{
	const osThreadAttr_t usart_Rx = {
		.name = "usartRx",
		.stack_size = 256 * 4,
		.priority = osPriorityNormal3,
	};
	usartRx_task = (TaskHandle_t)osThreadNew(vUsartRxTask, NULL, &usart_Rx);
	
//    BaseType_t ret = xTaskCreate(vUsartRxTask,
//                                 "UartRx",
//                                 STACK_UART_RX,
//                                 NULL,
//                                 PRIO_UART_RX,
//                                 &usartRx_task);

//    /* 创建失败必须在开发期暴露出来，不要静默 */
//    configASSERT(ret == pdPASS);
}
