#include "stm32f4xx_hal.h"
#include "ringbuffer.h"

void ringbuf_Init(ringbuf_t *rb, uint8_t *buf, uint32_t size)
{
	rb->buf = buf;
	rb->mask = size - 1;
	rb->head = 0ul;
	rb->tail = 0ul;
	rb->drop = 0ul;
}

uint8_t ringbuf_put(ringbuf_t *rb, uint8_t c)
{
	uint32_t next = (rb->head + 1) & rb->mask;
	if(next == rb->tail)
	{
		rb->drop++;
		return 0;
	}
	rb->buf[rb->head] = c;
	rb->head = next;
	return 1;
}

uint8_t ringbuf_get(ringbuf_t *rb, uint8_t *c)
{
	if(rb->tail == rb->head)
	{
		return 0;
	}
	*c = rb->buf[rb->tail];
	rb->tail = (rb->tail + 1) & rb->mask;
	return 	1;
}

uint32_t ringbuf_used(const ringbuf_t *rb)
{
    return (rb->head - rb->tail) & rb->mask;
}

void ringbuf_flush(ringbuf_t *rb)
{
    rb->tail = rb->head;
}
