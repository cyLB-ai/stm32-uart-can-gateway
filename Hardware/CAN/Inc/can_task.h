#ifndef _CAN_TASK_H
#define _CAN_TASK_H

#include "stm32f4xx_hal.h"

typedef struct
{
	uint8_t seq;
	uint8_t dst;
	uint8_t cmd;
	uint8_t len;
	uint32_t can_id;
	uint8_t data[4];
}can_tx_req_t;

#define CANTX_QUEUE_SIZE 8


void vCANTask_Creat(void);

#endif
