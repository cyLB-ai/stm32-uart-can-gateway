/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * File Name          : freertos.c
  * Description        : Code for freertos applications
  ******************************************************************************
  * @attention
  *
  * Copyright (c) 2026 STMicroelectronics.
  * All rights reserved.
  *
  * This software is licensed under terms that can be found in the LICENSE file
  * in the root directory of this software component.
  * If no LICENSE file comes with this software, it is provided AS-IS.
  *
  ******************************************************************************
  */
/* USER CODE END Header */

/* Includes ------------------------------------------------------------------*/
#include "FreeRTOS.h"
#include "task.h"
#include "main.h"
#include "cmsis_os.h"

/* Private includes ----------------------------------------------------------*/
/* USER CODE BEGIN Includes */
#include "queue.h"
#include "bsp_can.h"
/* USER CODE END Includes */

/* Private typedef -----------------------------------------------------------*/
/* USER CODE BEGIN PTD */

/* USER CODE END PTD */

/* Private define ------------------------------------------------------------*/
/* USER CODE BEGIN PD */

/* USER CODE END PD */

/* Private macro -------------------------------------------------------------*/
/* USER CODE BEGIN PM */

/* USER CODE END PM */

/* Private variables ---------------------------------------------------------*/
/* USER CODE BEGIN Variables */
QueueHandle_t can_rx_queue;
static osThreadId_t can_slave_task_handle;
const osThreadAttr_t can_slave_task_attributes = {
  .name = "canSlave",
  .stack_size = 128 * 4,
  .priority = (osPriority_t) osPriorityNormal,
};
/* USER CODE END Variables */
/* Definitions for defaultTask */
osThreadId_t defaultTaskHandle;
const osThreadAttr_t defaultTask_attributes = {
  .name = "defaultTask",
  .stack_size = 128 * 4,
  .priority = (osPriority_t) osPriorityNormal,
};

/* Private function prototypes -----------------------------------------------*/
/* USER CODE BEGIN FunctionPrototypes */
static void can_slave_task(void *argument);
/* USER CODE END FunctionPrototypes */

void StartDefaultTask(void *argument);

void MX_FREERTOS_Init(void); /* (MISRA C 2004 rule 8.1) */

/* Hook prototypes */
void vApplicationMallocFailedHook(void);

/* USER CODE BEGIN 5 */
void vApplicationMallocFailedHook(void)
{
   /* vApplicationMallocFailedHook() will only be called if
   configUSE_MALLOC_FAILED_HOOK is set to 1 in FreeRTOSConfig.h. It is a hook
   function that will get called if a call to pvPortMalloc() fails.
   pvPortMalloc() is called internally by the kernel whenever a task, queue,
   timer or semaphore is created. It is also called by various parts of the
   demo application. If heap_1.c or heap_2.c are used, then the size of the
   heap available to pvPortMalloc() is defined by configTOTAL_HEAP_SIZE in
   FreeRTOSConfig.h, and the xPortGetFreeHeapSize() API function can be used
   to query the size of free heap space that remains (although it does not
   provide information on how the remaining heap might be fragmented). */
}
/* USER CODE END 5 */

/**
  * @brief  FreeRTOS initialization
  * @param  None
  * @retval None
  */
void MX_FREERTOS_Init(void) {
  /* USER CODE BEGIN Init */

  /* USER CODE END Init */

  /* USER CODE BEGIN RTOS_MUTEX */
  /* add mutexes, ... */
  /* USER CODE END RTOS_MUTEX */

  /* USER CODE BEGIN RTOS_SEMAPHORES */
  /* add semaphores, ... */
  /* USER CODE END RTOS_SEMAPHORES */

  /* USER CODE BEGIN RTOS_TIMERS */
  /* start timers, add new ones, ... */
  /* USER CODE END RTOS_TIMERS */

  /* USER CODE BEGIN RTOS_QUEUES */
  can_rx_queue = xQueueCreate(8, sizeof(can_rxmsg_t));
  if (can_rx_queue == NULL)
  {
    Error_Handler();
  }
  /* USER CODE END RTOS_QUEUES */

  /* Create the thread(s) */
  /* creation of defaultTask */
  defaultTaskHandle = osThreadNew(StartDefaultTask, NULL, &defaultTask_attributes);

  /* USER CODE BEGIN RTOS_THREADS */
  can_slave_task_handle = osThreadNew(can_slave_task, NULL, &can_slave_task_attributes);
  /* USER CODE END RTOS_THREADS */

  /* USER CODE BEGIN RTOS_EVENTS */
  /* add events, ... */
  /* USER CODE END RTOS_EVENTS */

}

/* USER CODE BEGIN Header_StartDefaultTask */
/**
  * @brief  Function implementing the defaultTask thread.
  * @param  argument: Not used
  * @retval None
  */
/* USER CODE END Header_StartDefaultTask */
void StartDefaultTask(void *argument)
{
  /* USER CODE BEGIN StartDefaultTask */
  /* Infinite loop */
  for(;;)
  {
    osDelay(1);
  }
  /* USER CODE END StartDefaultTask */
}

/* Private application code --------------------------------------------------*/
/* USER CODE BEGIN Application */

/* ===== 同 seq 去重缓存 =====
 * 背景：MCU1 在 200ms 没收到 ACK 时会用同一个 seq 重传。
 * 要求：同一个 (seq, cmd) 无论到达几次只执行一次；重复到达直接重发缓存的结果。
 * 容量 8：与 MCU1 事务槽数一致（最多 8 条同时在途），满了环形覆盖最旧一项。 */
#define SEQ_CACHE_SIZE 8u

typedef struct
{
  uint8_t used;
  uint8_t seq;
  uint8_t cmd;
  uint8_t err;
} seq_cache_t;

static seq_cache_t s_seq_cache[SEQ_CACHE_SIZE];
static uint8_t s_seq_cache_next = 0u;

static seq_cache_t *seq_cache_find(uint8_t seq, uint8_t cmd)
{
  for (uint8_t i = 0u; i < SEQ_CACHE_SIZE; i++)
  {
    if ((s_seq_cache[i].used != 0u) &&
        (s_seq_cache[i].seq == seq) &&
        (s_seq_cache[i].cmd == cmd))
    {
      return &s_seq_cache[i];
    }
  }
  return NULL;
}

static void seq_cache_store(uint8_t seq, uint8_t cmd, uint8_t err)
{
  seq_cache_t *slot = seq_cache_find(seq, cmd);

  if (slot == NULL)
  {
    slot = &s_seq_cache[s_seq_cache_next];
    s_seq_cache_next = (uint8_t)((s_seq_cache_next + 1u) % SEQ_CACHE_SIZE);
  }

  slot->used = 1u;
  slot->seq  = seq;
  slot->cmd  = cmd;
  slot->err  = err;
}

/* 执行从机命令并返回 err。
 * 目前只有 LED 翻转一个业务命令（PA5 低电平点亮）；
 * 未知命令暂按 0x00 处理，保持既有链路测试脚本兼容。 */
static uint8_t slave_exec(const can_rxmsg_t *msg)
{
  switch (msg->cmd)
  {
    case SLAVE_CMD_LED_TOGGLE:
      HAL_GPIO_TogglePin(LED_GPIO_Port, LED_Pin);
      return 0x00u;

    default:
      return 0x00u;
  }
}

static void can_slave_task(void *argument)
{
  can_rxmsg_t msg;

  osDelay(20);              /* 等调度器与 HAL 时基稳定后再初始化 CAN */
  bsp_can_init();

  for (;;)
  {
    if (xQueueReceive(can_rx_queue, &msg, portMAX_DELAY) != pdPASS)
    {
      continue;
    }

    /* 重传帧：seq 和 cmd 都相同，说明 MCU1 没收到上次 ACK。
     * 不重复执行，只把缓存的结果再发一次。 */
    seq_cache_t *hit = seq_cache_find(msg.seq, msg.cmd);
    if (hit != NULL)
    {
      bsp_can_send_ack(msg.seq, hit->err);
      continue;
    }

    /* 新命令：执行 → 记入缓存 → 回 ACK（单阶段：执行完才应答） */
    uint8_t err = slave_exec(&msg);
    seq_cache_store(msg.seq, msg.cmd, err);
    bsp_can_send_ack(msg.seq, err);
  }
}

/* USER CODE END Application */

