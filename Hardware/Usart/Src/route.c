#include "route.h"

static route_t routes[] = {
	{0x02, "slave1", 0x221u, 0u, 0u, 0u},
};

route_t *route_find(uint8_t dst)
{
	for(uint8_t i = 0; i < route_count(); i++)
	{
		if(routes[i].dst == dst) return &routes[i];
	}
	return NULL;
}
route_t *route_at(uint8_t index)
{
	return &routes[index];
}

uint8_t route_count(void)
{
	return (sizeof(routes) == 0)?0u:(sizeof(routes)/sizeof(routes[0]));
}
