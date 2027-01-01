#ifndef _CMD_TASK_H
#define _CMD_TASK_H

#include "stm32f4xx_hal.h"
#include "can_task.h"
#include "route.h"

/*只在cmd_task中以实现选择接收端*/
typedef struct
{
	uint8_t used;
	uint8_t seq;
	uint8_t src_cmd;
	uint8_t retry;
	uint32_t deadline;
	route_t *route;
	can_tx_req_t req;
}txn_t;

void CmdTxTask_Creat(void);

#endif
