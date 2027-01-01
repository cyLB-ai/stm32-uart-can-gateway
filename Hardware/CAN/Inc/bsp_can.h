#ifndef _BSP_CAN_H
#define _BSP_CAN_H

#include "stm32f4xx_hal.h"


/*can发送与接收队列大小*/
#define CANTX_QUEUE_SIZE 8
#define CANRX_QUEUE_SIZE 8
/*CAN设备ID*/
#define StdID 0x1FF
#define	FilterIDHigh_StdID (StdID << 5)
#define FilterIDNull 0x0000


typedef struct
{
	uint8_t dlc;
	uint8_t data[8];
}can_rx_msg_t;
                    
/*对CAN1外设初始化*/
void bsp_can_init(void);

#endif
