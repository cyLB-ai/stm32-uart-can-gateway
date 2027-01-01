# BUG 001 在bsp_can_init()处无限卡死，系统启动后无输出

**日期：**&#x32;026-12-07  
**模块**：CAN初始化/HAL时基/FreeRTOS调度中断优先级  
**严重程度**：高，系统无法正常运行  
**状态**：已解决

### 1. 现象

——在 'App_Task_Creat()' 中新增 'bsp_can_init()' 后，串口一条启动打印都未出现  
——将其注释后程序恢复正常运行，因此锁定问题所在

### 2. 假设与排除

| # | 假设                                              | 验证方法                                                     | 结论                             |
| - | ----------------------------------------------- | -------------------------------------------------------- | ------------------------------ |
| 1 | `HAL_CAN_ConfigFilter` 失败进入 `Error_Handler` 死循环 | 调试器 Halt，看 PC 与 Call Stack                               | 排除，停在 `HAL_CAN_Start` 内部 while |
| 2 | CAN1 时钟未使能                                      | 查 `HAL_CAN_MspInit` 有 `__HAL_RCC_CAN1_CLK_ENABLE()`      | 排除                             |
| 3 | CAN 收发器/总线硬件异常                                  | INAK 是外设内部状态，不依赖收发器                                      | 排除                             |
| 4 | 过滤器配置非法                                         | 读 HAL 源码，`ConfigFilter` 仅在 State 非 READY/LISTENING 时返回错误 | 排除，State=READY                 |
| 5 | `HAL_GetTick()` 不递增导致超时判据失效                     | 调试器 Watch `uwTick`，多次暂停值不变                               | **命中**                         |

### 3. 根因

两条时基被混在一起：

- **FreeRTOS 的 tick**：`SysTick_Handler` 已被 CMSIS-RTOS2 接管（`cmsis_os2.c` 中 `SysTick_Handler → xPortSysTickHandler`），不再调用 `HAL_IncTick()`
- **HAL 的 tick**：改由 `stm32f4xx_hal_timebase_tim.c` 用 TIM6 提供，`HAL_TIM_PeriodElapsedCallback` → `HAL_IncTick()`

而 `stm32f4xx_hal_conf.h` 中 `TICK_INT_PRIORITY = 15`（最低优先级），`FreeRTOSConfig.h` 中  
`configLIBRARY_MAX_SYSCALL_INTERRUPT_PRIORITY = 5`。

FreeRTOS 临界区执行 `BASEPRI = 5`，屏蔽所有**优先级数值 ≥ 5** 的中断。TIM6 的 15 ≥ 5，  
因此在 `osKernelInitialize()` 之后的启动阶段（内核对象初始化涉及临界区），  
\*\*TIM6 中断被屏蔽 → `uwTick` 冻结 → `HAL_CAN_Start` 的 10ms 超时判据永不为真 → 死循环。

### 4. 修改

> 将其移到调度器启动后的上下文   <u>* freertos.c StartDefaultTask() \*</u>  
> osDelay(20);  
> BSP_UART_Print("[boot] before can init");  
> bsp_can_init();  
> BSP_UART_Print("[boot] after can init");
