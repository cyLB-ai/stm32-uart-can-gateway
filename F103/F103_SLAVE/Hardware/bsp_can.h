#ifndef _BSP_CAN_H
#define _BSP_CAN_H

#include "stm32f1xx_hal.h"

/* 从机业务命令字（对应 MCU1 转发帧 [seq][dst][cmd][参数] 里的 cmd） */
#define SLAVE_CMD_LED_TOGGLE   0x20u

typedef struct
{
	uint8_t seq;
	uint8_t cmd;
	uint8_t len;
	uint8_t data[4];
}can_rxmsg_t;

void bsp_can_init(void);
void bsp_can_send_ack(uint8_t seq, uint8_t err);

#endif
