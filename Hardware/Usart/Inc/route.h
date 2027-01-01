#ifndef _ROUTE_H
#define _ROUTE_H

#include "stm32f4xx_hal.h"

typedef struct
{
	uint8_t dst;
	char *name;
	uint32_t can_id;
	uint32_t tx_cnt;
	uint32_t ok_cnt;
	uint32_t timeout_cnt;
}route_t;

route_t *route_find(uint8_t dst);
route_t *route_at(uint8_t index);
uint8_t route_count(void);

#endif
