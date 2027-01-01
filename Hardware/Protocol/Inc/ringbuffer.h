#ifndef _RINGBUFFER_H
#define _RINGBUFFER_H

#include <stdlib.h>
#include "stm32f4xx_hal.h"

typedef struct
{
	uint8_t *buf;
	uint32_t mask;
	volatile uint32_t head;
	volatile uint32_t tail;
	volatile uint32_t drop;
	
}ringbuf_t;

void ringbuf_Init(ringbuf_t *rb, uint8_t *buf, uint32_t size);
uint8_t ringbuf_put(ringbuf_t *rb, uint8_t c);
uint8_t ringbuf_get(ringbuf_t *rb, uint8_t *c);
uint32_t ringbuf_used(const ringbuf_t *rb);
void ringbuf_flush(ringbuf_t *rb);

#endif
