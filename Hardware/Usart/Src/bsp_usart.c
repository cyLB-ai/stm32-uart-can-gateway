#include "stm32f4xx_hal.h" 
#include "FreeRTOS.h"
#include "task.h"
#include "bsp_usart.h"
#include "ringbuffer.h"
#include "queue.h"
#include "semphr.h"
#include "uart_proto.h"
#include "string.h"

extern UART_HandleTypeDef huart1;
extern DMA_HandleTypeDef  hdma_usart1_rx;  
extern SemaphoreHandle_t xUartTxSemaphore;
extern QueueHandle_t g_tx_queue;

static uint8_t   s_dma_buf[UART_RX_DMA_SIZE];
static uint8_t   s_rb_buf[UART_RX_DMA_SIZE * 2u];  
static ringbuf_t s_rb;
static TaskHandle_t s_notify_task = NULL;

void BSP_USART_Init(TaskHandle_t notify_task)
{
	ringbuf_Init(&s_rb, s_rb_buf, sizeof(s_rb_buf));
	s_notify_task = notify_task;

	HAL_UARTEx_ReceiveToIdle_DMA(&huart1, s_dma_buf, UART_RX_DMA_SIZE);
	__HAL_DMA_DISABLE_IT(&hdma_usart1_rx, DMA_IT_HT);
}

void HAL_UARTEx_RxEventCallback(UART_HandleTypeDef *huart, uint16_t Size)
{
	if(huart->Instance != USART1) return;
	/* 隐患8-修复：统计接收字节与环形缓冲溢出丢弃字节。
	 * 这里是唯一的生产者（DMA/IDLE 中断上下文），在此累加不会与任务侧冲突。
	 * rx_bytes 必须对“进过 ISR 的每个字节”都计数（无论是否入环成功），
	 * 这样压测时才有恒等式：rx_bytes增量 = 成功入环 + rx_ring_drop增量。*/
	for(uint16_t i = 0; i < Size; i++)
	{
		g_stats.rx_bytes++;
		(void)ringbuf_put(&s_rb, s_dma_buf[i]);
	}
	g_stats.rx_ring_drop = s_rb.drop;   /* 环缓存的 drop 已是累计值，直接同步 */
	

	if (HAL_UARTEx_ReceiveToIdle_DMA(&huart1, s_dma_buf, UART_RX_DMA_SIZE) != HAL_OK) {
		huart1.RxState = HAL_UART_STATE_READY;
		HAL_UARTEx_ReceiveToIdle_DMA(&huart1, s_dma_buf, UART_RX_DMA_SIZE);
	}
	__HAL_DMA_DISABLE_IT(&hdma_usart1_rx, DMA_IT_HT);
	
	if (s_notify_task != NULL) {
        BaseType_t woken = pdFALSE;
        vTaskNotifyGiveFromISR(s_notify_task, &woken);
        portYIELD_FROM_ISR(woken);
    }
}

void HAL_UART_ErrorCallback(UART_HandleTypeDef *huart)
{
    if (huart->Instance != USART1) return;
    huart->ErrorCode = HAL_UART_ERROR_NONE;
    huart->RxState = HAL_UART_STATE_READY;
    HAL_UARTEx_ReceiveToIdle_DMA(&huart1, s_dma_buf, UART_RX_DMA_SIZE);
    __HAL_DMA_DISABLE_IT(&hdma_usart1_rx, DMA_IT_HT);
}

uint16_t BSP_UART_Read(uint8_t *out, uint32_t max_len)
{
    uint32_t n = 0;
    uint8_t  c;

    while ((n < max_len) && ringbuf_get(&s_rb, &c)) {
        out[n++] = c;
    }
    return n;
}

void HAL_UART_TxCpltCallback(UART_HandleTypeDef *huart)
{
  if(huart->Instance == USART1)
	{
		BaseType_t pxHigherPriorityTaskWoken = pdFALSE;
		xSemaphoreGiveFromISR(xUartTxSemaphore, &pxHigherPriorityTaskWoken);
		portYIELD_FROM_ISR(pxHigherPriorityTaskWoken);
	}
}

void BSP_UART_Send(const uint8_t *data, uint16_t len)
{
//   HAL_UART_Transmit(&huart1, (uint8_t *)data, len, 100);
	HAL_UART_Transmit_DMA(&huart1, data, len);
}

void BSP_UART_Print(const char *str)
{
	uint16_t len = 0; 
	while (str[len] != '\0') {
		len++;
	}
    HAL_UART_Transmit(&huart1, (uint8_t *)str, len, 100);
    HAL_UART_Transmit(&huart1, (uint8_t *)"\r\n", 2u, 100);
}

uint32_t BSP_UART_GetDropCount(void)
{
    return s_rb.drop;
}
