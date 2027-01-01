# -*- coding: utf-8 -*-
"""
gateway.py —— 多协议网关上位机库 + 命令行测试脚本

两种用法：
  1) 被 app.py 当库 import（图形界面用）
  2) 直接当测试脚本跑（只需要 pyserial，不需要 PySide6）：
         python gateway.py                 # 自检 → 自动找串口 → 跑常规测试
         python gateway.py COM5            # 指定串口跑常规测试
         python gateway.py COM5 --timeout  # 额外加测"超时重传"(需先拔掉 MCU2 的 CAN 线)

依赖：pip install pyserial

协议版本（与固件同步，改固件时必须同步改本文件顶部常量）：
  帧格式    : AA 55 LEN CMD DATA[LEN] CRC8 0D
              LEN 只数 DATA；CRC-8/ATM（poly 0x07, init 0）覆盖 LEN+CMD+DATA
  ACK 载荷  : [src_cmd][err][seq][data...]
              seq 是 PC 发转发帧时自带的流水号，网关原样带回；
              本地命令（VER/LED/STAT）应答里的 seq 恒为 0
  CAN 转发  : CMD=0x04，载荷 = [seq][dst][cmd][参数0..4]
              MCU1 转成 CAN 标准帧发给 MCU2，等 MCU2 的 CAN 应答后再回 ACK
              出错时 err = 0x01~0x05 之一；超时(无应答) err = 0x05
              参数超过 4 字节会被网关截断到 4 字节
"""

import os
import sys
import time
import struct

try:
    import serial
except ImportError:
    serial = None

# ===== 帧格式常量（proto.h:7-12）=====
SOF1 = 0xAA          # 帧头第一字节
SOF2 = 0x55          # 帧头第二字节
EOF  = 0x0D          # 帧尾

CMD_ACK  = 0x00      # 应答帧
CMD_VER  = 0x01      # 读固件版本
CMD_LED  = 0x02      # 控制 LED
CMD_STAT = 0x03      # 查询运行统计
CMD_CAN  = 0x04      # 转发一条命令给 MCU2（网关核心）
CMD_CLI  = 0x05      # ASCII 命令行接口

CLI_FLAG_LAST = 0x01  # CLI 应答分片 flag bit0=1 表示最后一片
PROTO_DATA_MAX = 60   # 单帧 DATA 最大字节数（与 proto.h 对应）

# LED 命令的 data[0] 取值（cmd_task.c cmd_led）
LED_OFF    = 0x00    # 灭
LED_ON     = 0x01    # 亮
LED_TOGGLE = 0x02    # 翻转

# 错误码（proto.h:18-23）
ERR_NAME = {
    0x00: 'OK',
    0x01: 'ERR_CMD',      # 未知命令字
    0x02: 'ERR_CRC',      # 帧校验失败
    0x03: 'ERR_PARAM',    # 参数长度/取值不对
    0x04: 'ERR_BUSY',     # 事务槽(8个)全满 或 发送队列满
    0x05: 'ERR_TIMEOUT',  # CAN 发出后 MCU2 没回 ACK（重传 2 次后超时）
}

# MCU2 的 CAN 过滤器只放行 StdId = 0x221 = (2<<8)|(dst<<4)|1，所以 dst 固定 2
CAN_DST_SLAVE = 0x02

# gw_stats_t 字段顺序，必须与 proto.h:75-84 完全一致
STAT_KEYS = ['rx_bytes', 'rx_ring_drop', 'rx_frame_ok', 'rx_frame_err',
             'cmd_q_drop', 'tx_q_drop', 'tx_frames']

DEFAULT_BAUD = 115200


# ===================================================================
# 协议层：CRC / 组帧 / 解帧（纯函数，不碰串口）
# ===================================================================
def crc8(data, crc=0):
    """CRC-8/ATM：多项式 0x07，初值 0x00，无反射，无异或输出。
    自检：crc8(b'123456789') == 0xF4"""
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def build(cmd, payload=b''):
    """组帧：SOF1 SOF2 LEN CMD DATA[len] CRC8 EOF
    LEN 只数 payload；CRC 覆盖 LEN+CMD+DATA（对应 proto.c proto_build_frame）"""
    payload = bytes(payload)
    body = bytes([len(payload), cmd & 0xFF]) + payload
    return bytes([SOF1, SOF2]) + body + bytes([crc8(body), EOF])


def build_forward(seq, dst, cmd, data=b''):
    """组一条"转发给 MCU2"的串口帧（CMD=0x04）
    载荷布局：[seq][dst][cmd][参数...]（参数 0..4 字节）"""
    payload = bytes([seq & 0xFF, dst & 0xFF, cmd & 0xFF]) + bytes(data)
    return build(CMD_CAN, payload)


def take_frame(rx):
    """从累积缓冲 rx(bytearray) 里解出一帧，返回 dict；数据没到齐返回 None。

    处理三种真实情况：
      噪声  -> 丢弃字节直到遇到帧头
      半包  -> 返回 None，等下次数据
      粘包  -> 取走一帧后外层继续循环解下一帧
    """
    while len(rx) >= 2:
        if rx[0] != SOF1 or rx[1] != SOF2:
            rx.pop(0)                      # 噪声：漂移校正
            continue
        if len(rx) < 4:
            return None                    # 连 LEN 都没收到
        n = rx[2]
        if len(rx) < 6 + n:
            return None                    # 半包：整帧还没到齐
        f = bytes(rx[:6 + n])
        del rx[:6 + n]
        return {
            'raw':     f,
            'len':     n,
            'cmd':     f[3],
            'payload': f[4:4 + n],
            'crc_ok':  crc8(f[2:4 + n]) == f[4 + n] and f[5 + n] == EOF,
        }
    return None


def hexs(b):
    """字节流转成 'AA 55 00' 这种好看的形式"""
    return ' '.join('%02X' % x for x in b) if b else '(空)'


def err_name(e):
    return ERR_NAME.get(e, 'ERR_?%02X' % e)


# ===================================================================
# 串口会话层
# ===================================================================
class GatewayError(Exception):
    """命令超时或固件返回错误"""
    pass


class Gateway:
    def __init__(self, port, baud=DEFAULT_BAUD):
        if serial is None:
            raise GatewayError('缺少 pyserial，请先执行: pip install pyserial')
        self.port = port
        self.ser = serial.Serial(port, baud, timeout=0.05)
        self.rx = bytearray()              # 累积缓冲，跨调用存活
        self.last_tx = None                # 最后一次发出的原始帧
        self.last_rx = None                # 最后一次收到的原始帧

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass

    # ---------- 底层收帧 ----------
    def _read_frame(self, deadline):
        """在 deadline 之前读出一帧（坏帧跳过）；超时返回 None"""
        while time.time() < deadline:
            n = self.ser.in_waiting
            d = self.ser.read(n if n else 1)
            if d:
                self.rx.extend(d)
            while True:
                r = take_frame(self.rx)
                if r is None:
                    break
                if r['crc_ok']:
                    return r
        return None

    # ---------- 一问一答 ----------
    def _txrx(self, cmd, payload=b'', timeout=0.5, seq=None):
        """发一帧、等一条对应 ACK。
        返回 (请求帧, 响应帧, 错误码, 数据段[去掉 src_cmd/err/seq 三字节])
        seq 不为 None 时，只接受 ACK 载荷里 seq 相同的应答。"""
        req = build(cmd, payload)
        self.ser.reset_input_buffer()      # 清掉上次残留，避免串帧
        self.rx.clear()
        self.ser.write(req)
        self.last_tx = req
        self.last_rx = None

        end = time.time() + timeout
        while True:
            r = self._read_frame(end)
            if r is None:
                raise GatewayError(
                    'cmd 0x%02X seq=%s 超时无响应（检查接线/波特率/固件）'
                    % (cmd, '-' if seq is None else '0x%02X' % seq))
            p = r['payload']
            if r['cmd'] != CMD_ACK or len(p) < 3:
                continue                   # 非 ACK 帧或载荷残缺，跳过
            if p[0] != cmd:
                continue                   # 不是这条命令的应答
            if seq is not None and p[2] != (seq & 0xFF):
                continue
            self.last_rx = r['raw']
            return req, r, p[1], p[3:]

    # ---------- 只发不等（用于并发/压测） ----------
    def send_only(self, cmd, payload=b''):
        frame = build(cmd, payload)
        self.ser.write(frame)
        self.last_tx = frame
        return frame

    def read_acks(self, duration):
        """在 duration 秒内收集所有遇到的 ACK，返回列表"""
        out = []
        end = time.time() + duration
        while True:
            r = self._read_frame(end)
            if r is None:
                break
            p = r['payload']
            if r['cmd'] == CMD_ACK and len(p) >= 3:
                self.last_rx = r['raw']
                out.append({'src': p[0], 'err': p[1], 'seq': p[2],
                            'data': p[3:], 'raw': r['raw']})
        return out

    # ---------- 语义 API ----------
    def version(self):
        """读固件版本，返回字符串如 'GW-V1.0'"""
        _, _, err, pl = self._txrx(CMD_VER, timeout=0.5)
        if err != 0:
            raise GatewayError('VER 失败: %s' % err_name(err))
        return pl.decode('ascii', errors='replace')

    def led(self, action):
        """控制 LED。action 取 LED_OFF / LED_ON / LED_TOGGLE

        固件的两种响应形态（cmd_task.c cmd_led）：
          真正执行了 -> 载荷 1 字节，表示"灯状态"：1 = 亮，0 = 灭
          已处于目标状态 -> 载荷是字符串如 'LED is already on'
        """
        _, _, err, pl = self._txrx(CMD_LED, bytes([action]), timeout=0.5)
        if err != 0:
            raise GatewayError('LED 失败: %s' % err_name(err))
        if len(pl) == 1:
            return '亮' if pl[0] == 1 else '灭'
        return pl.decode('ascii', errors='replace').strip()

    def stats(self, timeout=0.5):
        """查询运行统计，返回 7 个计数的字典"""
        _, _, err, pl = self._txrx(CMD_STAT, timeout=timeout)
        if err != 0:
            raise GatewayError('STAT 失败: %s' % err_name(err))
        return dict(zip(STAT_KEYS, struct.unpack('<7I', pl[:28])))

    def cli(self, seq, line, timeout=1.0):
        """发一条 ASCII 命令行，收齐所有分片，返回 (err, 文本)。
        请求帧：CMD=0x05，载荷 [seq][ASCII...]
        应答帧：载荷 [05][err][seq][flag][text...]，flag bit0=1 为最后一片。"""
        payload = bytes([seq & 0xFF]) + line.encode('ascii')
        req = build(CMD_CLI, payload)
        self.ser.reset_input_buffer()
        self.rx.clear()
        self.ser.write(req)
        self.last_tx = req
        self.last_rx = None

        out = bytearray()
        end = time.time() + timeout
        while True:
            r = self._read_frame(end)
            if r is None:
                raise GatewayError('CLI "%s" 超时无响应' % line)
            p = r['payload']
            if r['cmd'] != CMD_ACK or len(p) < 4 or p[0] != CMD_CLI:
                continue
            if p[2] != (seq & 0xFF):
                continue
            out += p[4:]
            self.last_rx = r['raw']
            if p[3] & CLI_FLAG_LAST:
                return p[1], out.decode('ascii', errors='replace')

    def flood(self, seconds=60.0, progress=None):
        """UART 满负荷压测（115200bps 持续灌入随机长度合法帧）。

        用 CMD_VER + 随机载荷（不改变系统状态）；按线速限速发送，
        边发边非阻塞回收网关的回包，防止 PC 接收缓冲溢出。
        统计前后 g_stats 差值并给出 PASS/FAIL。
        progress(sent_frames, elapsed_seconds) 可选进度回调。
        """
        import random
        rnd = random.Random(0x1234)
        s0 = self.stats()
        self.ser.reset_input_buffer()
        self.rx.clear()
        buf = bytearray()
        baud = self.ser.baudrate or DEFAULT_BAUD
        bps = baud / 10.0                 # 8N1 下每字节 10 bit
        t0 = time.time()
        sent_frames = 0
        sent_bytes = 0
        ack_frames = 0
        ack_bad = 0
        last_prog = 0.0

        while True:
            elapsed = time.time() - t0
            if elapsed >= seconds:
                break

            # 攒一小批（约 256 字节）再写，减少系统调用
            batch = []
            nbytes = 0
            while nbytes < 256:
                n = rnd.randint(0, PROTO_DATA_MAX)
                f = build(CMD_VER, os.urandom(n))
                batch.append(f)
                nbytes += len(f)
                sent_frames += 1
                sent_bytes += len(f)
            self.ser.write(b''.join(batch))

            # 按 115200bps 线速限速，避免把数据一次性堆进驱动缓冲
            ahead = sent_bytes - bps * (time.time() - t0)
            if ahead > 0:
                time.sleep(ahead / bps)

            # 非阻塞读走网关回包并解析
            while self.ser.in_waiting:
                buf.extend(self.ser.read(self.ser.in_waiting))
            while True:
                r = take_frame(buf)
                if r is None:
                    break
                if r['crc_ok']:
                    ack_frames += 1
                else:
                    ack_bad += 1

            if progress is not None:
                t = time.time() - t0
                if t - last_prog >= 1.0:
                    last_prog = t
                    progress(sent_frames, t)

        # 停发后等网关把在途回包发完、读干净
        drain_end = time.time() + 0.5
        while time.time() < drain_end:
            while self.ser.in_waiting:
                buf.extend(self.ser.read(self.ser.in_waiting))
            while True:
                r = take_frame(buf)
                if r is None:
                    break
                if r['crc_ok']:
                    ack_frames += 1
                else:
                    ack_bad += 1
            time.sleep(0.01)

        s1 = self.stats(timeout=2.0)
        delta = {k: s1[k] - s0[k] for k in STAT_KEYS}
        expect_frame_ok = sent_frames + 1      # 末次 STAT 请求自身也算一帧
        expect_bytes = sent_bytes + len(build(CMD_STAT))

        passed = (delta['rx_ring_drop'] == 0 and
                  delta['rx_frame_err'] == 0 and
                  delta['cmd_q_drop'] == 0 and
                  delta['rx_frame_ok'] == expect_frame_ok and
                  delta['rx_bytes'] == expect_bytes)
        return {
            'seconds': seconds,
            'sent_frames': sent_frames,
            'sent_bytes': sent_bytes,
            'ack_frames': ack_frames,
            'ack_bad': ack_bad,
            'delta': delta,
            'expect_frame_ok': expect_frame_ok,
            'expect_bytes': expect_bytes,
            'passed': passed,
        }

    def forward(self, seq, dst, cmd, data=b'', timeout=1.2):
        """转发一条命令给 MCU2，返回错误码 err（0x00 成功）。
        timeout 要大于固件重传总时长 ~600ms，否则会先在 PC 侧超时。"""
        payload = bytes([seq & 0xFF, dst & 0xFF, cmd & 0xFF]) + bytes(data)
        _, _, err, _ = self._txrx(CMD_CAN, payload, timeout=timeout, seq=seq)
        return err

    def stress(self, n=1000):
        """压力测试：连发 n 次读版本。返回 (总数, 失败数, 耗时秒)"""
        t0, bad = time.time(), 0
        for _ in range(n):
            try:
                self.version()
            except GatewayError:
                bad += 1
        return n, bad, time.time() - t0


# ===================================================================
# 串口端口辅助
# ===================================================================
def list_ports():
    """列出电脑上所有串口，返回 [(设备名, 描述), ...]"""
    if serial is None:
        return []
    from serial.tools import list_ports as _lp
    return [(p.device, p.description or '') for p in _lp.comports()]


def auto_detect(baud=DEFAULT_BAUD, per_port_timeout=0.3, skip_bluetooth=True):
    """自动查找网关：挨个串口发一条读版本命令，谁正确回应就是谁。
    返回 (端口, 版本字符串)；找不到返回 (None, None)。"""
    for dev, desc in list_ports():
        if skip_bluetooth and ('蓝牙' in desc or 'Bluetooth' in desc):
            continue
        try:
            g = Gateway(dev, baud)
        except Exception:
            continue                        # 端口被占用或打不开
        try:
            v = g.version()
        except Exception:
            g.close()
            continue
        g.close()
        return dev, v
    return None, None


# ===================================================================
# 命令行测试脚本
# ===================================================================
class Runner:
    def __init__(self):
        self.ok = 0
        self.fail = 0

    def check(self, cond, desc, detail=''):
        if cond:
            self.ok += 1
            print('  [PASS] %s%s' % (desc, ('  ' + detail) if detail else ''))
        else:
            self.fail += 1
            print('  [FAIL] %s%s' % (desc, ('  ' + detail) if detail else ''))

    def info(self, desc, detail=''):
        print('  [INFO] %s%s' % (desc, ('  ' + detail) if detail else ''))


def _selftest(r):
    print('\n== 1. 协议自检（不连板子）==')
    r.check(crc8(b'123456789') == 0xF4, 'CRC-8 自检 0xF4',
            '实得 0x%02X' % crc8(b'123456789'))
    r.check(build(CMD_VER) == bytes.fromhex('AA550001070D'),
            'VER 请求帧 = AA 55 00 01 07 0D', build(CMD_VER).hex(' ').upper())
    # 粘包：两帧连着放，应能连续解出两帧
    buf = bytearray(build(CMD_VER) + build(CMD_STAT))
    f1, f2 = take_frame(buf), take_frame(buf)
    r.check(f1 is not None and f2 is not None and len(buf) == 0,
            '粘包拆分（2 帧连在一起能分别解出）')


def _t_ver(r, gw):
    print('\n== 2. 读版本 VER ==')
    t0 = time.time()
    try:
        v = gw.version()
    except GatewayError as e:
        r.check(False, 'VER 有应答', str(e))
        return
    dt = (time.time() - t0) * 1000
    print('  TX: %s' % hexs(gw.last_tx))
    print('  RX: %s' % hexs(gw.last_rx))
    r.check(v == 'GW-V1.0', '版本 = GW-V1.0', '实得 "%s"  %.1f ms' % (v, dt))
    # 新格式 ACK 载荷前 3 字节必须是 [src_cmd=0x01][err=00][seq=00]
    p = gw.last_rx[4:-2]
    r.check(len(p) >= 3 and p[0] == CMD_VER and p[1] == 0 and p[2] == 0,
            'ACK 载荷 = [src_cmd][err][seq]', '00: ' + hexs(p[:3]))


def _t_led(r, gw):
    print('\n== 3. LED 控制 ==')
    for act, name in [(LED_ON, '亮'), (LED_OFF, '灭'), (LED_TOGGLE, '翻转')]:
        try:
            st = gw.led(act)
        except GatewayError as e:
            r.check(False, 'LED %s' % name, str(e))
            continue
        print('  TX: %s' % hexs(gw.last_tx))
        print('  RX: %s' % hexs(gw.last_rx))
        r.check(True, 'LED %s 应答' % name, '返回: %s' % st)


def _t_stat(r, gw):
    print('\n== 4. 运行统计 STAT ==')
    try:
        s = gw.stats()
    except GatewayError as e:
        r.check(False, 'STAT 有应答', str(e))
        return
    print('  RX: %s' % hexs(gw.last_rx))
    for k in STAT_KEYS:
        print('      %-14s = %d' % (k, s[k]))
    r.check(s['rx_frame_ok'] > 0, 'rx_frame_ok > 0（接收解析正常）')


def _t_fwd_basic(r, gw):
    print('\n== 5. CAN 转发（单条，等 ACK）==')
    cases = [
        (0x01, 0x02, 0x10, b''),                    # 无参数命令
        (0x02, 0x02, 0x11, b'\x01'),                # 1 字节参数
        (0x03, 0x02, 0x12, b'\x01\x02\x03\x04'),    # 满 4 字节参数（上限）
    ]
    for seq, dst, cmd, data in cases:
        t0 = time.time()
        try:
            err = gw.forward(seq, dst, cmd, data)
        except GatewayError as e:
            r.check(False, 'seq=0x%02X cmd=0x%02X' % (seq, cmd), str(e))
            continue
        dt = (time.time() - t0) * 1000
        print('  TX: %s' % hexs(gw.last_tx))
        print('  RX: %s' % hexs(gw.last_rx))
        r.check(err == 0, 'seq=0x%02X dst=0x%02X cmd=0x%02X 参数%d字节 -> OK'
                % (seq, dst, cmd, len(data)),
                'err=%s  %.1f ms' % (err_name(err), dt))


def _t_fwd_lost_params(r, gw):
    print('\n== 6. 参数负向测试（转发载荷不足 3 字节）==')
    try:
        _, _, err, _ = gw._txrx(CMD_CAN, b'\x09', timeout=0.5, seq=None)
    except GatewayError as e:
        r.check(False, '短载荷回 ERR_PARAM', str(e))
        return
    print('  TX: %s' % hexs(gw.last_tx))
    print('  RX: %s' % hexs(gw.last_rx))
    # 固件分支：f->len < 3 -> cmd_reply(f->cmd, ERR_PARAM, NULL, 0, seq=0)
    r.check(err == 0x03, 'err = 03(ERR_PARAM)', '实得 err=%s' % err_name(err))


def _t_fwd_seq9(r, gw):
    print('\n== 7. 连续 9 条转发（顺序等应答，seq 轮转复用槽位）==')
    bad = 0
    times = []
    for i in range(9):
        seq = 0x10 + i
        t0 = time.time()
        try:
            err = gw.forward(seq, CAN_DST_SLAVE, 0x20 + i, bytes([i]))
        except GatewayError as e:
            bad += 1
            print('  seq=0x%02X 异常: %s' % (seq, e))
            continue
        dt = (time.time() - t0) * 1000
        times.append(dt)
        if err != 0:
            bad += 1
        print('  seq=0x%02X cmd=0x%02X -> err=%s  %.1f ms'
              % (seq, 0x20 + i, err_name(err), dt))
    avg = sum(times) / len(times) if times else 0
    r.check(bad == 0, '9 条全部 err=00', '失败 %d 条，平均 %.1f ms/条' % (bad, avg))


def _t_fwd_burst(r, gw):
    print('\n== 8. 并发压测（一次写 9 帧不等应答，观察 BUSY/丢帧）==')
    print('  说明：8 个事务槽全满时第 9 条应回 BUSY(0x04)；')
    print('        处理够快的话也可能全 OK；若某条连应答都没有，看 STAT 的 cmd_q_drop')
    seqs = [0x30 + i for i in range(9)]
    buf = b''.join(build_forward(s, CAN_DST_SLAVE, 0x40 + i, b'') for i, s in enumerate(seqs))
    gw.ser.reset_input_buffer()
    gw.rx.clear()
    gw.ser.write(buf)
    gw.last_tx = buf
    acks = gw.read_acks(1.5)
    got = {}
    for a in acks:
        if a['src'] == CMD_CAN:
            got[a['seq']] = a['err']
    for s in seqs:
        if s in got:
            print('  seq=0x%02X -> err=%s' % (s, err_name(got[s])))
        else:
            print('  seq=0x%02X -> (无应答)' % s)
    n_ok = sum(1 for s in seqs if got.get(s) == 0x00)
    n_busy = sum(1 for s in seqs if got.get(s) == 0x04)
    n_lost = sum(1 for s in seqs if s not in got)
    print('  汇总：OK=%d  BUSY=%d  无应答=%d' % (n_ok, n_busy, n_lost))
    r.check(len(got) > 0 and all(e in (0x00, 0x04) for e in got.values()),
            '并发应答中只有 OK / BUSY（无 TIMEOUT 等异常）',
            '收到应答 %d 条' % len(got))


def _t_fwd_timeout(r, gw):
    print('\n== 9. 超时重传测试（需拔掉 MCU2 的 CAN 线 / MCU2 断电）==')
    seq = 0x50
    t0 = time.time()
    try:
        err = gw.forward(seq, CAN_DST_SLAVE, 0x60, b'', timeout=1.5)
    except GatewayError as e:
        r.check(False, '超时应有 err=05 应答', str(e))
        return
    dt = (time.time() - t0) * 1000
    print('  TX: %s' % hexs(gw.last_tx))
    print('  RX: %s' % hexs(gw.last_rx))
    r.check(err == 0x05, 'err = 05(ERR_TIMEOUT)', '实得 err=%s' % err_name(err))
    r.check(450 <= dt <= 1100, '超时时长约 600ms(200ms×3)', '实测 %.0f ms' % dt)
    # 超时后槽位应已释放：同 seq 再来一次仍应得到 05（而不是 BUSY）
    try:
        err2 = gw.forward(seq, CAN_DST_SLAVE, 0x60, b'', timeout=1.5)
    except GatewayError as e:
        r.check(False, '超时后槽位已释放', str(e))
        return
    r.check(err2 == 0x05, '同 seq 重发仍为 05（槽位已释放，未变 BUSY）',
            '实得 err=%s' % err_name(err2))


def main(argv):
    port = None
    want_timeout = False
    for a in argv:
        if a == '--timeout':
            want_timeout = True
        elif a in ('-h', '--help'):
            print(__doc__)
            return 0
        elif not a.startswith('-'):
            port = a
        else:
            print('未知参数: %s  （用 --help 看用法）' % a)
            return 2

    r = Runner()
    _selftest(r)

    if port is None:
        print('\n== 自动查找网关串口 ==')
        port, v = auto_detect()
        if port is None:
            print('  没找到网关。请检查：固件已烧录 / 串口助手已关闭 / 接线良好。')
            print('  也可以手动指定：python gateway.py COM5')
            return 1
        print('  找到 %s，固件 %s' % (port, v))

    try:
        gw = Gateway(port)
    except Exception as e:
        print('\n打开 %s 失败: %s' % (port, e))
        print('（最常见原因：串口助手还开着，同一 COM 口只能被一个程序占用）')
        return 1
    print('\n已打开 %s @ %d' % (port, DEFAULT_BAUD))

    try:
        _t_ver(r, gw)
        _t_led(r, gw)
        _t_stat(r, gw)
        _t_fwd_basic(r, gw)
        _t_fwd_lost_params(r, gw)
        _t_fwd_seq9(r, gw)
        _t_fwd_burst(r, gw)
        if want_timeout:
            _t_fwd_timeout(r, gw)
        else:
            print('\n（未做超时测试；拔掉 MCU2 的 CAN 线后加 --timeout 再跑一次）')
    finally:
        gw.close()

    print('\n================ 测试汇总 ================')
    print('  PASS: %d    FAIL: %d' % (r.ok, r.fail))
    return 0 if r.fail == 0 else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
