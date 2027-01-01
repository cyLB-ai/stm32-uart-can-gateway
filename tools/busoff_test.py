# -*- coding: utf-8 -*-
"""
busoff_test.py —— CAN 总线断开 / 恢复（BusOff + ABOM）黑盒测试

用法（在 tools 目录下，先关掉 app.py 和串口助手）：
    python busoff_test.py                # 自动找串口，测 30 秒
    python busoff_test.py COM11          # 指定串口，测 30 秒
    python busoff_test.py COM11 40       # 指定串口，测 40 秒

操作步骤：
    1. 脚本启动后先正常转发，应看到 err=OK；
    2. 看到连续 err=ERR_TIMEOUT 后，拔掉 CANH 或 CANL 任意一根，保持约 3 秒；
    3. 插回 CAN 线，等待脚本出现恢复打印；
    4. 脚本结束会给出：是否检测到故障、是否恢复、恢复耗时是否 <= 5 秒。

结果同时打印到屏幕并保存到 ../doc/busoff_<时间>.txt
"""

import os
import sys
import time

from gateway import Gateway, GatewayError, auto_detect, DEFAULT_BAUD, err_name

# F103 对未知命令(默认分支)只回 err=00、不做任何动作，适合用来探测链路
PROBE_CMD = 0xFF
CAN_DST = 0x02
RECOVER_LIMIT_S = 5.0


def main(argv):
    port = argv[0] if len(argv) >= 1 and not argv[0].startswith('-') else None
    seconds = float(argv[1]) if len(argv) >= 2 else 30.0

    if port is None:
        print('未指定串口，自动查找网关...')
        port, ver = auto_detect()
        if port is None:
            print('没找到网关：请检查固件 / 接线 / 串口助手是否占用')
            return 1
        print('找到网关: %s  固件 %s' % (port, ver))

    try:
        g = Gateway(port)
    except Exception as e:
        print('打开串口失败: %s' % e)
        return 1

    print('打开 %s @ %d，总线断开/恢复测试 %.0f 秒' % (port, DEFAULT_BAUD, seconds))
    print('提示：看到 err=ERR_TIMEOUT 时拔掉 CANH/CANL 约 3 秒再插回，脚本自动计时。\n')

    lines = []
    t0 = time.time()
    seq = 0
    had_fail = False
    fail_count = 0
    ok_count = 0
    first_fail_t = None
    last_fail_end = None
    recover_end = None
    rec_seq = None

    try:
        while time.time() - t0 < seconds:
            t_start = time.time() - t0
            err = None
            try:
                err = g.forward(seq & 0xFF, CAN_DST, PROBE_CMD, timeout=1.2)
            except GatewayError as e:
                msg = '%6.1f s  seq=0x%02X  PC_TIMEOUT (%s)' % (t_start, seq & 0xFF, e)
                print(msg, flush=True)
                lines.append(msg)
            else:
                msg = '%6.1f s  seq=0x%02X  %s' % (t_start, seq & 0xFF, err_name(err))
                print(msg, flush=True)
                lines.append(msg)

            t_end = time.time() - t0
            if err == 0:
                ok_count += 1
                if had_fail and recover_end is None:
                    recover_end = t_end
                    rec_seq = seq & 0xFF
                    print('>>> 检测到通信恢复：seq=0x%02X  err=OK  (t=%.1f s)'
                          % (rec_seq, t_end), flush=True)
            elif err is not None:
                fail_count += 1
                last_fail_end = t_end
                if not had_fail:
                    had_fail = True
                    first_fail_t = t_start
                    print('>>> 检测到首次失败（%s），时间 %.1f s；可以拔 CAN 线了'
                          % (err_name(err), first_fail_t), flush=True)

            seq = (seq + 1) & 0xFF
            time.sleep(0.1)
    except KeyboardInterrupt:
        print('\n用户中断测试')
    finally:
        g.close()

    summary = ['', '================ BusOff 恢复测试结果 ================',
               '时长        : %.1f s' % (time.time() - t0),
               '成功次数    : %d' % ok_count,
               '失败次数    : %d' % fail_count]
    passed = False
    if not had_fail:
        summary.append('结论        : 未检测到失败（可能没拔线，或接线/波特率不对）')
        summary.append('              FAIL（未覆盖故障场景）')
    elif recover_end is None:
        summary.append('首次失败    : %.1f s' % first_fail_t)
        summary.append('结论        : 拔线后未观察到恢复通信 → FAIL')
    else:
        gap = recover_end - last_fail_end
        summary.append('首次失败    : %.1f s' % first_fail_t)
        summary.append('恢复成功    : %.1f s（seq=0x%02X）' % (recover_end, rec_seq))
        summary.append('恢复耗时    : %.1f s（从最后一次失败结束到首个 OK；'
                       '人工插回时刻在两者之间，真实时间 ≤ 此值）' % gap)
        passed = gap <= RECOVER_LIMIT_S
        summary.append('判定        : %s（要求 <= %.0f s，无需复位）'
                       % ('PASS' if passed else 'FAIL', RECOVER_LIMIT_S))

    for line in summary:
        print(line)
    lines.extend(summary)

    try:
        doc_dir = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'doc'))
        os.makedirs(doc_dir, exist_ok=True)
        path = os.path.join(doc_dir, 'busoff_%s.txt' % time.strftime('%Y%m%d_%H%M%S'))
        with open(path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
        print('结果已保存: %s' % path)
    except Exception as e:
        print('保存日志失败（不影响结果）: %s' % e)

    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
