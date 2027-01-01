#include "uart_proto.h"
#include "stm32f4xx_hal.h"
#include "string.h"

typedef enum
{
	ST_SOF1 = 0,
	ST_SOF2,
	ST_LEN,
	ST_CMD,
	ST_DATA,
	ST_CRC,
	ST_EOF,
}proto_state_t;

/*在运行时完成crc校验以检验数据可靠性*/
static uint8_t crc8_step(uint8_t crc, uint8_t byte)
{
	crc ^= byte;
	for(uint8_t i = 0; i < 8; i++)
	{
		if(crc & 0x80)
		{
			crc = (uint8_t)(crc << 1) ^ 0x07;
		}
		else
		{
			crc = (uint8_t)(crc << 1);
		}
	}
	return crc;
}

uint8_t crc8(uint8_t crc, uint8_t len, uint8_t *data)
{
	for(uint8_t i = 0; i < len; i++)
	{
		crc = crc8_step(crc, data[i]);
	}
	return crc;
}

/*重置协议帧状态*/
void proto_reset(proto_parser_t *p)
{
	p->state = ST_SOF1;
	p->len = 0x00u;
	p->cmd = 0x00u;
	p->data_idx = 0x00u;
	p->local_crc = 0x00u;
	p->remote_crc = 0x00u;
}
/*初始化协议帧状态*/
void proto_init(proto_parser_t *p)
{
	proto_reset(p);
	p->last_time = HAL_GetTick();
}

/*检测发送是否超时*/
void proto_check_timeout(proto_parser_t *p)
{
    if (p->state == ST_SOF1)
    {
        return;                        
    }

    if ((HAL_GetTick() - p->last_time) > 200)
    {
        proto_reset(p);
    }
}

/*逐字节喂入*/
parse_state_t proto_feed(proto_parser_t *p, uint8_t byte, proto_frame_t *out)
{
	if(p == NULL || out == NULL)
	{
		return PRASE_CONT;
	}
	
	p->last_time = HAL_GetTick();
	
	switch(p->state)
	{
		case ST_SOF1:
			if(byte == PROTO_SOF1) p->state = ST_SOF2;
			break;
		case ST_SOF2:
			if(byte == PROTO_SOF2) p->state = ST_LEN;
			else if (byte == PROTO_SOF1) p->state = ST_SOF2;/*缺漏:如果传入AA AA 55就会导致漏掉正确帧*/
			else p->state = ST_SOF1;
			break;
		case ST_LEN:
			p->len = byte;
			if(p->len > PROTO_DATA_MAX)
			{
				proto_reset(p);
				return PRASE_ERR;
			}
			p->local_crc = crc8_step(p->local_crc, p->len);
			p->state = ST_CMD;
			break;
		case ST_CMD:
			p->cmd = byte;
			p->local_crc = crc8_step(p->local_crc, p->cmd);
			if(p->len == 0x00u)
			{
				p->state = ST_CRC;
			}
			else
			{
				p->state = ST_DATA;
			}
			break;
		case ST_DATA:
			p->data[p->data_idx] = byte;
			p->data_idx++;
			if(p->data_idx >= p->len)
			{
				p->local_crc = crc8(p->local_crc, p->len, p->data);
				p->state = ST_CRC;
			}
			break;
		case ST_CRC:
			p->remote_crc = byte;
			p->state = ST_EOF;
			break;
		case ST_EOF:
			if(byte ==	PROTO_EOF && p->local_crc == p->remote_crc)
			{
				out->len = p->len;
				out->cmd = p->cmd;
				if (p->len > 0u)
				{
					for(uint8_t i = 0; i < p->len; i++)	out->data[i] = p->data[i];
				}
				proto_reset(p);
				return PRASE_OK;
			}
			proto_reset(p);
			return PRASE_ERR;
		default:
			proto_reset(p);
			break;
	}
	return PRASE_CONT;
}

/*组装一条完整的数据包*/
uint16_t proto_build_frame(uint8_t *out, uint16_t out_max, uint8_t cmd, uint8_t *data, uint8_t len)
{
	uint16_t need;
	
	if(out == NULL || len > PROTO_DATA_MAX) return 0;
	
	need = (uint16_t)(6 + len);
	if(need > out_max) return 0;
	
	out[0] = PROTO_SOF1;
	out[1] = PROTO_SOF2;
	out[2] = len;
	out[3] = cmd;
	if(len > 0) memcpy(&out[4], data, len);
	
	out[4 + len] = crc8(0x00, len + 2, &out[2]);
	out[5 + len] = PROTO_EOF;
	return need;
}
