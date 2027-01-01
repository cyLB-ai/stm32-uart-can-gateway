# RTOS 多协议网关（UART ↔ CAN）

基于 **STM32F407 + FreeRTOS** 的串口↔CAN 协议网关，配套 **STM32F103C8T6** 从机节点。系统实现 UART DMA+IDLE 不定长帧接收、环形缓冲解耦、自定义协议解析、带事务管理的 CAN 转发（seq 匹配、重传、超时、路由表）、从机同 seq 去重、ASCII CLI 诊断、任务心跳看门狗与运行统计。

## 主要特性与实测结果

| 项目 | 实现 | 实测/结论 |
|---|---|---|
| UART 接收 | DMA + IDLE + 512B 环形缓冲 + 任务通知 | 115200bps 满负荷 30 分钟：571451 帧 / 20568323 字节（平均约 11427 B/s，约 99.2% 线速），`rx_frame_ok`、`rx_bytes` 与发送完全一致，`ring_drop/frame_err/cmd_q_drop = 0` |
| CAN 转发 | 8 槽事务表、seq 匹配、200ms×3 重传（总 600ms 超时）、路由表 | 非法 dst 回 `ERR_PARAM` 不占槽；拔掉从机约 600ms 回 `ERR_TIMEOUT` |
| CAN 总线恢复 | `AutoBusOff = ENABLE`（ABOM） | 拔插 CANH/CANL 后 **0.5s** 恢复通信（要求 ≤5s），无需复位 |
| 从机去重 | 8 项 `(seq, cmd)` 缓存，命中重发缓存 ACK | 同 seq 连发只执行一次（LED 只翻一次） |
| 可观测性 | CLI 5 条：`help/task/stat/reset/route` + 7 项运行统计 | 可读任务栈水位、路由计数、丢帧计数 |
| 可靠性 | 4 任务心跳 + `defaultTask` 汇总喂狗，IWDG ≈1.25s | 连续运行约 23 小时（实测 23.17h）无复位，栈水位稳定 |
| 栈水位 | 每任务 1024B（defaultTask 512B） | 最小剩余：usartRx 756B / cmd_task 632B（长稳期间偶发最低 600B）/ tx_task 820B / can_task 796B |

> 详细设计、需求与测试数据见 [doc/需求规格说明书.md](doc/需求规格说明书.md)、[doc/设计说明书.md](doc/设计说明书.md)、[doc/测试报告.md](doc/测试报告.md)。

## 硬件与接线

主控：STM32F407（168MHz，APB1 42MHz）；从机：STM32F103C8T6（72MHz，APB1 36MHz）；CAN 500kbps。

| 连接 | 引脚/说明 |
|---|---|
| USB-TTL ↔ F407 | USB-TTL RXD ← PA9 (USART1_TX)；USB-TTL TXD → PA10 (USART1_RX)；GND 共地 |
| F407 CAN1 ↔ 收发器 | PA12 (CAN1_TX) → 收发器 TXD；PA11 (CAN1_RX) ← 收发器 RXD |
| F103 CAN1 ↔ 收发器 | PA12 (CAN_TX) → 收发器 TXD；PA11 (CAN_RX) ← 收发器 RXD |
| CAN 总线 | 两个收发器 CANH↔CANH、CANL↔CANL；总线两端各接 120Ω 终端电阻；两块板 GND 共地 |
| F103 LED | PA5 接 LED 阴极、LED 阳极接 3.3V（低电平点亮，命令 `0x20` 翻转） |

```text
PC ──USB-TTL(115200)──▶ PA9/PA10 STM32F407 ──CAN1(500k)──▶ TJA1050 ──CANH/CANL──▶ TJA1050 ──▶ PA11/PA12 STM32F103
                                 │                                                             │
                                 └─ 事务表/路由表/CLI/统计/IWDG                                  └─ 去重缓存 + PA5 LED
```

## 软件架构

```text
应用层   cmd_task.c（命令分发 / 事务管理 / CLI）+ route.c（路由表）
协议层   uart_proto.c（帧解析 / 组帧 / CRC8）+ ringbuffer.c（环形缓冲）
BSP 层   bsp_usart.c（DMA+IDLE 收发）+ bsp_can.c（CAN 过滤器/中断/收发）
HAL/硬件  USART1、CAN1、DMA、IWDG
```

**任务设计**

| 任务 | 职责 | 优先级 | 栈 | 阻塞点 |
|---|---|---|---|---|
| cmd_task | 命令分发、事务管理、CLI | AboveNormal4 | 1024B | 命令队列 10ms |
| can_task | CAN 收发、事件投递 | AboveNormal2 | 1024B | CAN 接收队列 10ms |
| tx_task | UART DMA 发送 | AboveNormal1 | 1024B | 发送队列 100ms 超时 |
| usartRx | UART 接收解析 | Normal3 | 1024B | 任务通知 20ms |
| defaultTask | CAN 初始化、看门狗检查 | Normal | 512B | osDelay 100ms |

> 优先级实际数值（CMSIS 枚举值直接作为 FreeRTOS 优先级，数值越大越高）：cmd_task=36、can_task=34、tx_task=33、usartRx=27、defaultTask=24；`configMAX_PRIORITIES=56`。

**数据流**：PC 帧 → UART DMA → 环形缓冲 → `usartRx` 解析 → `g_cmd_queue` → `cmd_task` 查路由表/事务槽 → `g_cantx_queue` → `can_task` 组 CAN 帧 → F103 执行/去重并发 ACK → CAN RX0 中断 → `can_task` 投递 → `cmd_task` 匹配 seq → `g_tx_queue` → `tx_task` DMA 发送 → PC。

## 协议速览

**UART 帧**：`AA 55 LEN CMD DATA[LEN] CRC8 0D`（CRC-8/ATM，poly 0x07，init 0x00，覆盖 `LEN+CMD+DATA`，LEN≤60）

**UART 命令字**：`0x00 ACK`、`0x01 VER`、`0x02 LED`（网关板 LED）、`0x03 STAT`、`0x04 CAN 转发`、`0x05 CLI`、`0xF0 EVT_CAN`

> 注意：UART `0x02` 控制网关（F407）LED；转发给 F103 从机的 CAN 命令字由转发载荷中的 `cmd` 指定，目前 `0x20` = 翻转从机 PA5 LED，两者处于不同层、不冲突。

**ACK 载荷**：`[src_cmd][err][seq][data...]`（CLI 应答在 seq 后多 1 字节 `flag`，bit0=1 表示最后一片）

**转发命令载荷**：`[seq][dst][cmd][参数0..4]`

**错误码**：`00 OK`、`01 ERR_CMD`、`02 ERR_CRC`、`03 ERR_PARAM`、`04 ERR_BUSY`、`05 ERR_TIMEOUT`

**CAN 帧**：ID `StdId = (prio<<8) | (dst<<4) | src`；网关→从机命令 ID `0x221`，数据 `[0x00][seq][cmd][len][data0..3]`；从机→网关 ACK ID `0x112`，数据 `[0x01][seq][err][0...]`

**CLI**（`CMD=0x05`，载荷 `[seq][ASCII]`）：`help` / `task` / `stat` / `reset` / `route`

## 目录结构

```text
Core/                   F407 CubeMX 生成代码（main/freertos/iwdg/can/usart 等）
Hardware/
  Usart/                bsp_usart / usart_task / cmd_task / route / bsp_usart.h 等
  CAN/                  bsp_can / can_task
  Protocol/             uart_proto（帧解析/组帧/CRC）、ringbuffer
F103/F103_SLAVE/        F103 从机工程（CubeMX + Keil）
MDK-ARM/                F407 Keil 工程（Project.uvprojx）
doc/                    需求/设计/测试文档与实测日志（flood/busoff/longrun）
tools/                  Python 上位机与测试脚本
  gateway.py            协议库（CRC/组帧/解帧/CLI/flood）+ 基础测试
  app.py                PySide6 图形调试界面
  flood_test.py         UART 满负荷压测
  busoff_test.py        CAN 断开/恢复测试
  longrun_test.py       长稳记录（栈水位/统计/复位检测）
  README.md             上位机脚本说明
```

## 快速上手

1. **编译烧录固件**
   - F407：Keil 打开 `MDK-ARM/Project.uvprojx`，编译并烧录；
   - F103：Keil 打开 `F103/F103_SLAVE/MDK-ARM/F103_SLAVE.uvprojx`，编译并烧录（需先烧从机再烧网关，或同时上电均可）。
2. **安装上位机依赖**
   ```powershell
   pip install pyserial
   pip install PySide6      # 仅 app.py 需要
   ```
3. **运行图形界面或命令行**
   ```powershell
   cd tools
   python app.py                      # 图形界面：打开串口 → 读版本/LED/任务水位/路由表/压测 60s
   python gateway.py COM11            # 基础协议测试
   python flood_test.py COM11 60      # 60 秒满负荷压测（1800 秒为 30 分钟）
   python busoff_test.py COM11 40     # 拔插 CAN 线测恢复时间
   python longrun_test.py COM11 24    # 约 24 小时长稳记录（可传小时数）
   ```
   把 `COM11` 换成实际串口号；脚本运行前先关闭 `app.py` 和串口助手（同一 COM 口只能被一个程序占用）。

## 测试数据与文档

| 文件 | 内容 |
|---|---|
| [doc/需求规格说明书.md](doc/需求规格说明书.md) | 需求、接口、验收标准 |
| [doc/设计说明书.md](doc/设计说明书.md) | 架构、任务、模块设计、决策与限制 |
| [doc/测试报告.md](doc/测试报告.md) | 用例、实测数据、缺陷记录、验收对照 |
| [doc/flood_20261231_004626.txt](doc/flood_20261231_004626.txt) | 30 分钟满负荷压测原始日志 |
| [doc/busoff_20261231_132856.txt](doc/busoff_20261231_132856.txt) | CAN 断开恢复原始日志 |
| [doc/longrun_20270101_014236.csv](doc/longrun_20270101_014236.csv) | 约 23 小时长稳采样数据（栈水位/统计） |
| [doc/BUGLOG.md](doc/BUGLOG.md) | 调试问题记录 |

## 已知限制

- 校验采用 CRC8（未升级 CRC16）；
- 仅支持 CAN 标准帧，未实现 CAN FD / 扩展帧；
- 未实现 OLED / I2C 显示、BusOff 软件错误计数（ABOM 硬件自动恢复，黑盒验证）；
- CLI 暂不支持带参数命令（`can send` 等），路由表仅含一个从机节点（dst=0x02 → ID 0x221）；
- F103 去重缓存掉电丢失，跨重启的重复命令可能执行一次，业务命令建议设计为幂等；
- 满负荷时 TX 回包队列可能丢包（`tx_q_drop`），不影响 UART 接收侧零丢帧指标。
