# -*- coding: utf-8 -*-
"""
app.py —— 多协议网关图形界面

运行方式（在 tools 目录下）：
    python app.py

前置：pip install pyserial PySide6

设计原则：本文件只负责"显示"和"把按钮翻译成一次 API 调用"，
不碰 CRC、不拼字节 —— 那是 gateway.py 的事。
"""

import sys

try:
    from PySide6.QtWidgets import (
        QApplication, QWidget, QVBoxLayout, QHBoxLayout,
        QPushButton, QComboBox, QTextEdit, QLabel)
    from PySide6.QtGui import QFont
    from PySide6.QtCore import QThread, Signal
except ImportError:
    sys.exit(
        '缺少 PySide6，无法启动图形界面。\n'
        '请先执行：\n'
        '    pip install PySide6\n'
        '然后再运行：python app.py'
    )

from gateway import (Gateway, GatewayError, list_ports, auto_detect,
                     LED_OFF, LED_ON, LED_TOGGLE, DEFAULT_BAUD, err_name)


def hexs(b):
    """字节流转成 'AA 55 00' 这种好看的形式"""
    return ' '.join('%02X' % x for x in b) if b else '(空)'


class FloodWorker(QThread):
    """后台线程跑 UART 满负荷压测，避免 60s 阻塞界面"""
    progress = Signal(int, float)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, gw, seconds):
        super().__init__()
        self.gw = gw
        self.seconds = seconds

    def run(self):
        try:
            res = self.gw.flood(
                self.seconds,
                progress=lambda n, t: self.progress.emit(n, t))
            self.done.emit(res)
        except Exception as e:
            self.failed.emit(str(e))


class App(QWidget):
    def __init__(self):
        super().__init__()
        self.gw = None
        self.flood_worker = None
        self.cli_seq = 0x10
        self._flood_last_prog = -999.0
        self.action_btns = []
        self.setWindowTitle('RTOS 多协议网关 · 调试上位机')
        self.resize(960, 620)
        self._build()
        self._refresh_ports()
        self.log.append('就绪。点「自动查找」让程序自己找网关，或手动选串口后点「打开」。')

    # ---------- 界面搭建 ----------
    def _build(self):
        root = QVBoxLayout(self)

        r1 = QHBoxLayout()
        r1.addWidget(QLabel('串口'))
        self.port = QComboBox()
        self.port.setMinimumWidth(260)
        r1.addWidget(self.port)
        for txt, fn in [('刷新', self._refresh_ports),
                        ('自动查找', self._auto_find)]:
            b = QPushButton(txt)
            b.clicked.connect(fn)
            r1.addWidget(b)
        self.b_open = QPushButton('打开')
        self.b_open.clicked.connect(self.on_open)
        r1.addWidget(self.b_open)
        r1.addStretch()
        root.addLayout(r1)

        r2 = QHBoxLayout()
        for txt, fn in [('读版本',    self.on_ver),
                        ('LED 灭',    lambda: self.on_led(LED_OFF)),
                        ('LED 亮',    lambda: self.on_led(LED_ON)),
                        ('LED 翻转',  lambda: self.on_led(LED_TOGGLE)),
                        ('运行统计',  self.on_stat),
                        ('压力 1000', self.on_stress),
                        ('清空日志',  lambda: self.log.clear())]:
            b = QPushButton(txt)
            b.clicked.connect(fn)
            r2.addWidget(b)
            if txt != '清空日志':
                self.action_btns.append(b)
        root.addLayout(r2)

        r3 = QHBoxLayout()
        for txt, fn in [('任务水位', lambda: self.on_cli('task')),
                        ('路由表',   lambda: self.on_cli('route')),
                        ('重置统计', lambda: self.on_cli('reset')),
                        ('CLI 帮助', lambda: self.on_cli('help'))]:
            b = QPushButton(txt)
            b.clicked.connect(fn)
            r3.addWidget(b)
            self.action_btns.append(b)
        self.b_flood = QPushButton('压测 60s')
        self.b_flood.clicked.connect(self.on_flood)
        r3.addWidget(self.b_flood)
        self.action_btns.append(self.b_flood)
        r3.addStretch()
        root.addLayout(r3)

        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setLineWrapMode(QTextEdit.NoWrap)
        f = QFont('Consolas')
        f.setPointSize(10)
        self.log.setFont(f)
        root.addWidget(self.log)

    # ---------- 端口：程序怎么知道用哪个 COM ----------
    def _refresh_ports(self):
        """扫描电脑上的串口，填进下拉框"""
        self.port.clear()
        ps = list_ports()
        if not ps:
            self.log.append('未发现串口：确认 USB 转串口已插好、驱动已安装')
            return
        for dev, desc in ps:
            self.port.addItem('%s   %s' % (dev, desc[:45]), dev)

    def _auto_find(self):
        """挨个串口发读版本命令，谁正确回答就是网关"""
        self.log.append('正在扫描所有串口...')
        QApplication.processEvents()          # 让界面先刷出来，别卡住
        port, ver = auto_detect()
        if port:
            for i in range(self.port.count()):
                if self.port.itemData(i) == port:
                    self.port.setCurrentIndex(i)
                    break
            self.log.append('  找到网关: %s   固件 %s' % (port, ver))
        else:
            self.log.append('  没找到。请检查：固件已烧录 / 串口助手已关闭 / 波特率一致')

    # ---------- 连接 ----------
    def on_open(self):
        if self.gw:
            self.gw.close()
            self.gw = None
            self.b_open.setText('打开')
            self.log.append('串口已关闭')
            return
        dev = self.port.currentData() or self.port.currentText().split()[0]
        try:
            self.gw = Gateway(dev)
        except Exception as e:
            self.log.append('打开失败: %s' % e)
            self.log.append('  （最常见原因：串口助手还开着，同一个 COM 口只能被一个程序占用）')
            return
        self.b_open.setText('关闭')
        self.log.append('已打开 %s @ %d' % (dev, DEFAULT_BAUD))

    # ---------- 统一执行入口：未连接 / 超时 / 显示 都在这里处理 ----------
    def _run(self, title, fn):
        if not self.gw:
            self.log.append('请先点「打开」连接串口')
            return
        try:
            result = fn()
        except GatewayError as e:
            self.log.append('%s 失败: %s' % (title, e))
            return
        except Exception as e:
            self.log.append('%s 异常: %s' % (title, e))
            return

        # 双栏显示：原始字节在上，解析结果在下
        if self.gw.last_tx:
            self.log.append('>> %s' % hexs(self.gw.last_tx))
        if self.gw.last_rx:
            self.log.append('<< %s' % hexs(self.gw.last_rx))
        self.log.append('   %s: %s' % (title, result))
        self.log.append('')

    def on_ver(self):
        self._run('版本', lambda: self.gw.version())

    def on_led(self, act):
        self._run('LED', lambda: self.gw.led(act))

    def on_stat(self):
        def f():
            s = self.gw.stats()
            lines = ['%s = %d' % (k, v) for k, v in s.items()]
            return '\n      ' + '\n      '.join(lines)
        self._run('统计', f)

    def on_stress(self):
        def f():
            n, bad, dt = self.gw.stress(1000)
            return '%d 帧 / 失败 %d / 耗时 %.1f s' % (n, bad, dt)
        self._run('压力测试', f)

    # ---------- CLI 命令（复用固件的 ASCII 命令行） ----------
    def on_cli(self, line):
        if not self.gw:
            self.log.append('请先点「打开」连接串口')
            return
        seq = self.cli_seq
        self.cli_seq = (self.cli_seq + 1) & 0xFF

        def f():
            err, text = self.gw.cli(seq, line)
            return 'err=%s\n%s' % (err_name(err), text.rstrip())
        self._run('CLI %s' % line, f)

    # ---------- UART 满负荷压测（后台线程，避免界面卡死） ----------
    def _set_actions_enabled(self, enabled):
        for b in self.action_btns:
            b.setEnabled(enabled)

    def on_flood(self):
        if not self.gw:
            self.log.append('请先点「打开」连接串口')
            return
        if self.flood_worker is not None and self.flood_worker.isRunning():
            self.log.append('压测正在进行中...')
            return
        seconds = 60.0
        self._flood_last_prog = -999.0
        self.log.append('>>> 开始 %.0f 秒 UART 满负荷压测（115200bps，请勿切换串口）...'
                        % seconds)
        self._set_actions_enabled(False)
        self.flood_worker = FloodWorker(self.gw, seconds)
        self.flood_worker.progress.connect(self._on_flood_progress)
        self.flood_worker.done.connect(self._on_flood_done)
        self.flood_worker.failed.connect(self._on_flood_fail)
        self.flood_worker.finished.connect(self._on_flood_finished)
        self.flood_worker.start()

    def _on_flood_progress(self, n, t):
        if t - self._flood_last_prog >= 5.0:
            self._flood_last_prog = t
            self.log.append('    ... %.0f s，已发送 %d 帧' % (t, n))

    def _on_flood_done(self, res):
        d = res['delta']
        lines = [
            '压测完成：%.1f s，发送 %d 帧 / %d 字节' % (
                res['seconds'], res['sent_frames'], res['sent_bytes']),
            '  rx_frame_ok  +%d（期望 +%d）' % (
                d['rx_frame_ok'], res['expect_frame_ok']),
            '  rx_bytes     +%d（期望 +%d）' % (
                d['rx_bytes'], res['expect_bytes']),
            '  ring_drop    +%d   frame_err +%d   cmd_q_drop +%d' % (
                d['rx_ring_drop'], d['rx_frame_err'], d['cmd_q_drop']),
            '  tx_q_drop    +%d   tx_frames +%d   (回包侧，仅供参考)' % (
                d['tx_q_drop'], d['tx_frames']),
            '  收到的回包帧数 %d（坏帧 %d）' % (
                res['ack_frames'], res['ack_bad']),
            '  结论：%s' % ('PASS（满负荷零丢帧）' if res['passed'] else 'FAIL'),
        ]
        self.log.append('\n'.join(lines))
        self.log.append('')

    def _on_flood_fail(self, msg):
        self.log.append('压测失败: %s' % msg)

    def _on_flood_finished(self):
        self._set_actions_enabled(True)
        self.b_flood.setEnabled(True)
        self.flood_worker = None

    def closeEvent(self, e):
        if self.flood_worker is not None and self.flood_worker.isRunning():
            self.flood_worker.wait(2000)
        if self.gw:
            self.gw.close()
        super().closeEvent(e)


if __name__ == '__main__':
    app = QApplication(sys.argv)
    w = App()
    w.show()
    sys.exit(app.exec())
