#include "stm32f1xx_hal.h"                  // Device header
#include "main.h"
#include "can.h"
#include "bsp_can.h"
#include "string.h"
#include "FreeRTOS.h"
#include "queue.h"

extern QueueHandle_t can_rx_queue;

void bsp_can_init(void)
{
	/*配置过滤器：只收 MCU1 下发给 MCU2 的命令帧 ID=0x221（标准数据帧）*/
	CAN_FilterTypeDef CAN_Filter_InitStructure = {0};

	uint32_t id   = (uint32_t)0x221u << 21;                            /* STID[10:0] 在 bit31:21 */
	uint32_t mask = ((uint32_t)0x7FFu << 21) | (1u << 2) | (1u << 1);  /* 比较 STID + IDE + RTR */

	CAN_Filter_InitStructure.FilterActivation = ENABLE;
	CAN_Filter_InitStructure.FilterBank = 13;
	CAN_Filter_InitStructure.FilterFIFOAssignment = CAN_FILTER_FIFO0;
	CAN_Filter_InitStructure.FilterIdHigh = (uint16_t)(id >> 16);
	CAN_Filter_InitStructure.FilterIdLow = (uint16_t)(id & 0xFFFFu);
	CAN_Filter_InitStructure.FilterMaskIdHigh = (uint16_t)(mask >> 16);
	CAN_Filter_InitStructure.FilterMaskIdLow = (uint16_t)(mask & 0xFFFFu);
	CAN_Filter_InitStructure.FilterMode = CAN_FILTERMODE_IDMASK;
	CAN_Filter_InitStructure.FilterScale = CAN_FILTERSCALE_32BIT;
	CAN_Filter_InitStructure.SlaveStartFilterBank = 14;

	if(HAL_CAN_ConfigFilter(&hcan, &CAN_Filter_InitStructure) != HAL_OK)
	{
		Error_Handler();
	}

	/*CAN1 RX0 中断：优先级 5（= configLIBRARY_MAX_SYSCALL_INTERRUPT_PRIORITY，允许调 FromISR）*/
	HAL_NVIC_SetPriority(CAN1_RX0_IRQn, 5, 0);
	HAL_NVIC_EnableIRQ(CAN1_RX0_IRQn);

	/*启动CAN外设*/
	if(HAL_CAN_Start(&hcan) != HAL_OK)
	{
		Error_Handler();
	}

	HAL_CAN_ActivateNotification(&hcan, CAN_IT_RX_FIFO0_MSG_PENDING | CAN_IT_ERROR | CAN_IT_BUSOFF);
}

/*向 MCU1 回复 ACK：StdID = 0x112（prio=1, dst=1, src=2）*/
void bsp_can_send_ack(uint8_t seq, uint8_t err)
{
	CAN_TxHeaderTypeDef hdr = {0};
	uint8_t d[8] = {0};
	uint32_t mb;

	hdr.StdId = (1u << 8) | (1u << 4) | 2u;   /* 0x112 */
	hdr.IDE = CAN_ID_STD;
	hdr.DLC = 8;
	hdr.RTR = CAN_RTR_DATA;

	d[0] = 0x01;    /* TYPE_ACK */
	d[1] = seq;
	d[2] = err;
	d[3] = 0;

	HAL_CAN_AddTxMessage(&hcan, &hdr, d, &mb);
}

void HAL_CAN_RxFifo0MsgPendingCallback(CAN_HandleTypeDef *hcan)
{
	CAN_RxHeaderTypeDef r;
	uint8_t data[8];
	can_rxmsg_t rmsg;

	if(hcan->Instance != CAN1) return;
	if(HAL_CAN_GetRxMessage(hcan, CAN_RX_FIFO0, &r, data) != HAL_OK) return;
	if(r.DLC < 4) return;            /* 头部 type/seq/cmd/len 都不全 */
	if(data[0] != 0x00) return;      /* 只处理命令帧（CMD）*/
	if(data[3] > 4) return;          /* 参数长度超过 can_rxmsg_t.data[4] */

	rmsg.seq = data[1];
	rmsg.cmd = data[2];
	rmsg.len = data[3];
	memcpy(rmsg.data, &data[4], rmsg.len);

	BaseType_t pxHigherPriorityTaskWoken = pdFALSE;
	xQueueSendFromISR(can_rx_queue, &rmsg, &pxHigherPriorityTaskWoken);
	portYIELD_FROM_ISR(pxHigherPriorityTaskWoken);
}
