#include "stm32f4xx_hal.h"  
#include "main.h"
#include "FreeRTOS.h"
#include "queue.h"
#include "string.h"
#include "bsp_can.h"

extern CAN_HandleTypeDef hcan1;
extern QueueHandle_t g_canrx_queue;
static CAN_RxHeaderTypeDef rxHeader = {0};
static uint8_t rxData[8];


void bsp_can_init(void)                          
{
	 /*初始化配置CAN过滤器*/
	CAN_FilterTypeDef CAN_Filter_InitStructure = {0};
	CAN_Filter_InitStructure.FilterActivation = ENABLE;
	CAN_Filter_InitStructure.FilterBank = 13;
	CAN_Filter_InitStructure.FilterFIFOAssignment = CAN_FILTER_FIFO0;
	CAN_Filter_InitStructure.FilterMode       = CAN_FILTERMODE_IDMASK;
	CAN_Filter_InitStructure.FilterScale      = CAN_FILTERSCALE_32BIT;
	CAN_Filter_InitStructure.FilterIdHigh     = 0x0000;
	CAN_Filter_InitStructure.FilterIdLow      = 0x0000;
	CAN_Filter_InitStructure.FilterMaskIdHigh = 0x0000;
	CAN_Filter_InitStructure.FilterMaskIdLow  = 0x0000;
	CAN_Filter_InitStructure.SlaveStartFilterBank = 14;    /* 别用 0 */
	if(HAL_CAN_ConfigFilter(&hcan1, &CAN_Filter_InitStructure) != HAL_OK)
	{
		Error_Handler();
	} 
	/*启动CAN*/
	HAL_CAN_Start(&hcan1);
	/*开启对应中断*/
	HAL_CAN_ActivateNotification(&hcan1, CAN_IT_RX_FIFO0_MSG_PENDING);
}

void HAL_CAN_RxFifo0MsgPendingCallback(CAN_HandleTypeDef *hcan)
{
	can_rx_msg_t rx;
	if(hcan->Instance == CAN1)
	{
		if(HAL_CAN_GetRxMessage(&hcan1, CAN_RX_FIFO0, &rxHeader, rxData) != HAL_OK) return;
		rx.dlc = rxHeader.DLC;
		memcpy(rx.data, rxData, rxHeader.DLC);
		BaseType_t pxHigherPriorityTaskWoken = pdFALSE;
		xQueueSendFromISR(g_canrx_queue, &rx, &pxHigherPriorityTaskWoken);
		portYIELD_FROM_ISR(pxHigherPriorityTaskWoken);
	}
}
