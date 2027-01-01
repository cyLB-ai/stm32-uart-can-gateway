# 上位机调试工具使用说明

这些 Python 文件**不属于 Keil 工程**，在电脑上单独运行，通过 USB 转串口和 STM32 通信。

```
[本目录的 Python]  ←─USB 转串口─→  [STM32 里的固件]
```

## 安装依赖

```powershell
pip install pyserial
pip install PySide6      # 仅 app.py 需要
```

## 脚本说明

| 文件 | 作用 | 运行示例 |
|---|---|---|
| `gateway.py` | 协议库（CRC/组帧/解帧/CLI/flood）+ 基础测试脚本 | `python gateway.py COM11` |
| `app.py` | PySide6 图形界面（读版本/LED/统计/任务水位/路由表/压测 60s） | `python app.py` |
| `flood_test.py` | UART 满负荷压测（随机长度合法帧） | `python flood_test.py COM11 1800` |
| `busoff_test.py` | CAN 断开/恢复黑盒测试 | `python busoff_test.py COM11 40` |
| `longrun_test.py` | 长稳记录（定时查 task/stat/route + 转发探测，写 CSV/LOG） | `python longrun_test.py COM11 24` |

运行前先关闭其它占用同一个 COM 口的程序（`app.py`、串口助手等）。  
`gateway.py` 顶部的常量（命令字、错误码、`STAT_KEYS`）必须与固件 `Hardware/Protocol/Inc/uart_proto.h` 保持一致。

更完整的项目说明见根目录 [README.md](../README.md)。
