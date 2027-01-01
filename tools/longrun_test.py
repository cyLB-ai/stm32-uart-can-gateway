# -*- coding: utf-8 -*-
"""
longrun_test.py —— 72 小时长稳记录脚本

用法（在 tools 目录下，先关掉 app.py 和串口助手）：
    python longrun_test.py COM11            # 默认跑 72 小时，每 5 分钟采样一次
    python longrun_test.py COM11 72         # 同上
    python longrun_test.py COM11 0.02 10    # 快速自测：0.02 小时(72s)，每 10s 采样

每次采样：
    1) 发送一条转发探测（cmd=0xFF 无副作用）确认 CAN 链路还通；
    2) CLI 查 task  （四个任务剩余栈字节，用 uxTaskGetStackHighWaterMark）
    3) CLI 查 stat  （接收/丢帧统计）
    4) CLI 查 route（路由表计数）
脚本持续记录统计计数，若发现 `rx_frame_ok` 等累计值变回 0（复位）或串口重连，
会记为一次 reboot 并打日志；同时保持串口打开，复位后 boot 打印也会被记入日志。

输出：
    ../doc/longrun_<时间>.csv  —— 结构化数据，可用于画栈水位曲线
    ../doc/longrun_<时间>.log  —— 人读日志（含复位/异常事件）
    结束时打印各任务最小剩余栈、reboot 次数、PASS/FAIL。
"""

import csv
import datetime
import os
import re
import sys
import time

from gateway import Gateway, GatewayError, auto_detect, DEFAULT_BAUD, err_name

PROBE_CMD = 0xFF
CAN_DST = 0x02


def parse_task(text):
    """解析 CLI task 输出：'usartRx prior=27,free=756B' -> {'usartRx': 756}"""
    free = {}
    for m in re.finditer(r'(\w+)\s+prio(?:r)?=\d+,\s*free=(\d+)B', text):
        free[m.group(1)] = int(m.group(2))
    return free


def parse_stat(text):
    """解析 CLI stat 输出：'rx_bytes=123 drop=0 ok=5 ...' -> dict"""
    return {m.group(1): int(m.group(2))
            for m in re.finditer(r'(\w+)\s*=\s*(\d+)', text)}


def parse_route(text):
    """解析 CLI route 输出第一行的 tx/ok/to 计数"""
    m = re.search(r'tx=(\d+)\s+ok=(\d+)\s+to=(\d+)', text)
    if not m:
        return None
    return {'tx': int(m.group(1)), 'ok': int(m.group(2)), 'to': int(m.group(3))}


def stamp():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def main(argv):
    port = argv[0] if len(argv) >= 1 and not argv[0].startswith('-') else None
    hours = float(argv[1]) if len(argv) >= 2 else 72.0
    interval = float(argv[2]) if len(argv) >= 3 else 300.0
    total_s = hours * 3600.0

    if port is None:
        print('未指定串口，自动查找网关...')
        port, ver = auto_detect()
        if port is None:
            print('没找到网关：请检查固件 / 接线 / 串口助手是否占用')
            return 1
        print('找到网关: %s  固件 %s' % (port, ver))

    doc_dir = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'doc'))
    os.makedirs(doc_dir, exist_ok=True)
    base = os.path.join(doc_dir, 'longrun_%s' % time.strftime('%Y%m%d_%H%M%S'))
    csv_path = base + '.csv'
    log_path = base + '.log'

    logf = open(log_path, 'w', encoding='utf-8')
    csvf = open(csv_path, 'w', encoding='utf-8', newline='')
    fields = ['wall_time', 'elapsed_h', 'reboots', 'probe_err',
              'usartRx_free', 'cmd_task_free', 'tx_task_free', 'can_task_free',
              'rx_bytes', 'rx_frame_ok', 'rx_ring_drop', 'rx_frame_err',
              'cmd_q_drop', 'tx_q_drop', 'tx_frames',
              'route_tx', 'route_ok', 'route_to', 'note']
    writer = csv.DictWriter(csvf, fieldnames=fields)
    writer.writeheader()

    def log(line):
        print(line, flush=True)
        logf.write(line + '\n')
        logf.flush()

    log('[%s] 长稳测试启动: port=%s hours=%.3f interval=%.0fs' % (
        stamp(), port, hours, interval))

    gw = None
    seq = 0
    reboots = 0
    errors = 0
    samples = 0
    prev_ok = None          # 上一次 stat 的 rx_frame_ok，用来判断是否复位
    min_free = {}
    t0 = time.time()
    next_sample = t0
    interrupted = False

    def open_gw():
        try:
            g = Gateway(port)
            log('[%s] 串口已打开 %s @ %d' % (stamp(), port, DEFAULT_BAUD))
            return g
        except Exception as e:
            log('[%s] 打开串口失败: %s' % (stamp(), e))
            return None

    gw = open_gw()

    try:
        while time.time() - t0 < total_s:
            now = time.time()
            if now < next_sample:
                time.sleep(min(next_sample - now, 1.0))
                continue
            next_sample += interval

            elapsed_h = (now - t0) / 3600.0
            row = {k: '' for k in fields}
            row['wall_time'] = stamp()
            row['elapsed_h'] = '%.4f' % elapsed_h
            row['reboots'] = reboots
            note = []

            if gw is None:
                gw = open_gw()
                if gw is None:
                    errors += 1
                    row['note'] = 'open failed'
                    writer.writerow(row)
                    csvf.flush()
                    time.sleep(2.0)
                    continue

            # 1) CAN 转发探测（同时验证 F103 去重：每次换新 seq）
            seq = (seq + 1) & 0xFF
            try:
                pe = gw.forward(seq, CAN_DST, PROBE_CMD, timeout=1.2)
                row['probe_err'] = pe
                if pe != 0:
                    note.append('probe=%s' % err_name(pe))
            except GatewayError as e:
                row['probe_err'] = -1
                note.append('probe timeouts: %s' % e)

            # 2) CLI task
            task_text = ''
            free = {}
            try:
                err, task_text = gw.cli((seq + 1) & 0xFF, 'task', timeout=2.0)
                free = parse_task(task_text)
                for name, val in free.items():
                    row['%s_free' % name] = val
                    min_free[name] = min(min_free.get(name, val), val)
                if not free:
                    note.append('task parse empty')
            except GatewayError as e:
                note.append('task err: %s' % e)
                try:
                    gw.close()
                except Exception:
                    pass
                gw = None
                errors += 1

            # 如果需要重连（task 失败），先重连再继续后面的查询
            if gw is None:
                gw = open_gw()
                if gw is None:
                    row['note'] = '; '.join(note)
                    writer.writerow(row)
                    csvf.flush()
                    continue

            # 3) CLI stat
            try:
                err, stat_text = gw.cli((seq + 2) & 0xFF, 'stat', timeout=2.0)
                st = parse_stat(stat_text)
                row['rx_bytes'] = st.get('rx_bytes', '')
                row['rx_frame_ok'] = st.get('ok', '')
                row['rx_ring_drop'] = st.get('drop', '')
                row['rx_frame_err'] = st.get('err', '')
                row['cmd_q_drop'] = st.get('cmd_drop', '')
                row['tx_q_drop'] = st.get('tx_drop', '')
                row['tx_frames'] = st.get('tx', '')
                cur_ok = st.get('ok')
                if prev_ok is not None and cur_ok is not None and cur_ok < prev_ok:
                    reboots += 1
                    row['reboots'] = reboots
                    note.append('REBOOT detected (rx_frame_ok %d -> %d)' % (prev_ok, cur_ok))
                if cur_ok is not None:
                    prev_ok = cur_ok
            except GatewayError as e:
                note.append('stat err: %s' % e)
                errors += 1

            # 4) CLI route
            try:
                err, route_text = gw.cli((seq + 3) & 0xFF, 'route', timeout=2.0)
                rt = parse_route(route_text)
                if rt:
                    row['route_tx'] = rt['tx']
                    row['route_ok'] = rt['ok']
                    row['route_to'] = rt['to']
            except GatewayError as e:
                note.append('route err: %s' % e)
                errors += 1

            samples += 1
            row['note'] = '; '.join(note)
            writer.writerow(row)
            csvf.flush()

            summary = ('[%s] t=%.2fh reboot=%d probe=%s free(task)=%s rx_bytes=%s ok=%s '
                       'drop=%s err=%s cmd_drop=%s tx_drop=%s%s' % (
                           stamp(), elapsed_h, reboots,
                           row['probe_err'] if row['probe_err'] != '' else '-',
                           free,
                           row['rx_bytes'], row['rx_frame_ok'],
                           row['rx_ring_drop'], row['rx_frame_err'],
                           row['cmd_q_drop'], row['tx_q_drop'],
                           (' | ' + row['note']) if row['note'] else ''))
            log(summary)
    except KeyboardInterrupt:
        interrupted = True
        log('[%s] 用户中断长稳测试' % stamp())
    finally:
        if gw is not None:
            try:
                gw.close()
            except Exception:
                pass
        dur_h = (time.time() - t0) / 3600.0
        summary = [
            '',
            '================ 长稳测试汇总 ================',
            '端口        : %s' % port,
            '运行时长    : %.3f 小时（%.1f 秒）' % (dur_h, dur_h * 3600.0),
            '采样次数    : %d' % samples,
            '检测到复位  : %d 次' % reboots,
            '查询异常    : %d 次' % errors,
            '各任务最小剩余栈(字节): %s' % (min_free if min_free else '无数据'),
            '结果        : %s' % ('INTERRUPTED' if interrupted else
                                  ('PASS' if (reboots == 0 and samples > 0) else 'FAIL')),
            'CSV         : doc/%s' % os.path.basename(csv_path),
            '日志        : doc/%s' % os.path.basename(log_path),
        ]
        for line in summary:
            print(line)
            logf.write(line + '\n')
        logf.close()
        csvf.close()

    return 0 if (not interrupted and reboots == 0 and samples > 0) else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
