#ifndef _PROTO_H
#define _PROTO_H

#include "stm32f4xx_hal.h"

/*====帧协议===*/
#define PROTO_SOF1 0xAA
#define PROTO_SOF2 0x55
#define PROTO_EOF	 0x0D

#define PROTO_DATA_MAX  60
#define PROTO_FRAME_MAX (PROTO_DATA_MAX+6)

#define TX_QUEUE_SIZE 8
#define CMD_QUEUE_SIZE 8

//错误码
#define PROTO_OK 0x00
#define PROTO_ERR_CMD 0x01
#define PROTO_ERR_CRC 0x02
#define PROTO_ERR_PARAM 0x03
#define PROTO_ERR_BUSY 0x04
#define PROTO_ERR_TIMOUT 0x05

// 命令字
#define	PROTO_CMD_ACK 0x00		
#define	PROTO_CMD_VER 0x01
#define	PROTO_CMD_LED 0x02
#define	PROTO_CMD_STAT 0x03   /* 隐患8：查询网关运行统计（丢帧/错误计数） */
#define PROTO_CMD_CAN 0x04
#define PROTO_CMD_CLI 0x05
#define PROTO_CMD_EVT_CAN 0xF0

typedef struct
{
	uint8_t len;
	uint8_t cmd;
	uint8_t data[PROTO_DATA_MAX];
}proto_frame_t;

typedef struct
{
	uint8_t state;
	uint8_t len;
	uint8_t cmd;
	uint8_t data_idx;
	uint8_t data[PROTO_DATA_MAX];
	uint8_t remote_crc;
	uint8_t local_crc;
	uint32_t last_time;
}proto_parser_t;

/* 解析结果约定：0 = 无事发生（还没凑齐），正 = 成功，负 = 失败。
 * ERR 绝不能是 0 —— 否则 "if (proto_feed(...))" 会把出错当成功/当假，
 * 这类坑在 C 里出过一次就够记一辈子，所以用显式赋值把语义钉死。 */
typedef enum
{
	PRASE_CONT = 0,     /* 还没凑齐一帧，继续喂字节 */
	PRASE_OK   = 1,     /* 收满一帧且 CRC/EOF 校验通过 */
	PRASE_ERR  = -1,    /* 长度/CRC/EOF 校验失败，解析器已自动复位 */
}parse_state_t;

typedef struct
{
	uint8_t len;
	uint8_t data[PROTO_FRAME_MAX];
}tx_msg_t;

/*==== 隐患8-修复：网关运行统计 ====
 * 背景：原代码在所有"队列满"分支都直接丢弃且不留痕，现场只能看到"命令无响应"，
 *       无法区分是丢帧、CRC 错还是任务卡死。
 * 设计：全部为 32 位只增计数器，由各生产者就地累加（不额外加锁）。
 *       结构体本身就是 STAT 命令的应答载荷，上位机按同一布局解析即可。
 * 并发说明：Cortex-M4 上对对齐的 uint32_t 写入是单条 STR、且只有"递增"这一种
 *       读改写，与任务/ISR 竞争的最坏结果是少计一次，不影响作为观测指标使用。*/
typedef struct
{
	uint32_t rx_bytes;      /* 经环形缓冲累计接收的字节数 */
	uint32_t rx_ring_drop;  /* 环形缓冲溢出丢弃的字节数（ringbuf_put 满） */
	uint32_t rx_frame_ok;   /* 协议解析成功的帧数 */
	uint32_t rx_frame_err;  /* 协议解析失败的帧数（长度/CRC/EOF 校验不通过） */
	uint32_t cmd_q_drop;    /* 命令队列满 → 丢弃的帧数 */
	uint32_t tx_q_drop;     /* 发送队列满 → 丢弃的帧数 */
	uint32_t tx_frames;     /* 累计成功发送的帧数 */
} gw_stats_t;

extern gw_stats_t g_stats;

/* 编译期护栏：STAT 应答必须能装进一帧 ACK 载荷，否则 cmd_reply 会静默截断。
 * 若此处报"数组大小为负"，说明统计结构体变大了，需同步调整协议参数。 */
typedef char _gw_stats_size_check[(sizeof(gw_stats_t) <= (PROTO_DATA_MAX - 2u)) ? 1 : -1];

void proto_init(proto_parser_t *p);
void proto_reset(proto_parser_t *p);
void proto_check_timeout(proto_parser_t *p);
parse_state_t proto_feed(proto_parser_t *p, uint8_t byte, proto_frame_t *out);
uint16_t proto_build_frame(uint8_t *out, uint16_t out_max, uint8_t cmd, uint8_t *data, uint8_t len);

#endif
