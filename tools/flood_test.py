# -*- coding: utf-8 -*-
"""
flood_test.py —— UART 满负荷压测脚本（30 分钟验收用）

用法（在 tools 目录下）：
    python flood_test.py                # 自动找串口，跑 60 秒
    python flood_test.py COM11 1800     # 指定串口，跑 1800 秒（30 分钟）
    python flood_test.py COM11 60

运行前请关闭 app.py 和串口助手（同一 COM 口不能被两个程序同时占用）。
结果同时打印到屏幕并保存到 ../doc/flood_<时间>.txt
"""

import os
import sys
import time

from gateway import Gateway, GatewayError, auto_detect, DEFAULT_BAUD


def main(argv):
    port = argv[0] if len(argv) >= 1 else None
    seconds = float(argv[1]) if len(argv) >= 2 else 60.0

    if port is None:
        print('未指定串口，自动查找网关...')
        port, ver = auto_detect()
        if port is None:
            print('没找到网关：请检查固件 / 接线 / 串口助手是否占用')
            return 1
        print('找到网关: %s  固件 %s' % (port, ver))

    print('打开 %s @ %d，压测 %.0f 秒...' % (port, DEFAULT_BAUD, seconds))
    try:
        g = Gateway(port)
    except Exception as e:
        print('打开串口失败: %s' % e)
        return 1

    last = [-1]
    lines = []

    def show(n, t):
        k = int(t) // 60
        if k != last[0]:
            last[0] = k
            msg = '%6.1f s，已发送 %6d 帧' % (t, n)
            print(msg, flush=True)
            lines.append(msg)

    try:
        res = g.flood(seconds, progress=show)
    except GatewayError as e:
        print('压测失败: %s' % e)
        g.close()
        return 1
    except KeyboardInterrupt:
        print('\n用户中断压测')
        g.close()
        return 130
    finally:
        g.close()

    d = res['delta']
    summary = [
        '',
        '================ 压测结果 ================',
        '时长        : %.1f s' % res['seconds'],
        '发送        : %d 帧 / %d 字节' % (res['sent_frames'], res['sent_bytes']),
        'rx_frame_ok : +%d（期望 +%d）' % (d['rx_frame_ok'], res['expect_frame_ok']),
        'rx_bytes    : +%d（期望 +%d）' % (d['rx_bytes'], res['expect_bytes']),
        'rx_ring_drop: +%d' % d['rx_ring_drop'],
        'rx_frame_err: +%d' % d['rx_frame_err'],
        'cmd_q_drop  : +%d' % d['cmd_q_drop'],
        'tx_q_drop   : +%d  (回包侧，仅供参考)' % d['tx_q_drop'],
        'tx_frames   : +%d  (回包侧，仅供参考)' % d['tx_frames'],
        '回包解析    : %d 帧（坏帧 %d）' % (res['ack_frames'], res['ack_bad']),
        '结论        : %s' % ('PASS（UART 满负荷接收零丢帧）'
                             if res['passed'] else 'FAIL'),
    ]
    lines.extend(summary)
    for line in summary:
        print(line)

    # 保存到 doc 目录，作为测试报告素材
    try:
        doc_dir = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'doc'))
        os.makedirs(doc_dir, exist_ok=True)
        name = 'flood_%s.txt' % time.strftime('%Y%m%d_%H%M%S')
        path = os.path.join(doc_dir, name)
        with open(path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
        print('结果已保存: %s' % path)
    except Exception as e:
        print('保存日志失败（不影响结果）: %s' % e)

    return 0 if res['passed'] else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
