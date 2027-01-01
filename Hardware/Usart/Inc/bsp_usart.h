#ifndef _BSP_USART_H
#define _BSP_USART_H

#include "task.h"

#define UART_RX_DMA_SIZE 256u

void BSP_USART_Init(TaskHandle_t notify_task);
uint16_t BSP_UART_Read(uint8_t *out, uint32_t max_len);
void BSP_UART_Send(const uint8_t *data, uint16_t len);
void BSP_UART_Print(const char *str);
uint32_t BSP_UART_GetDropCount(void);

#endif
