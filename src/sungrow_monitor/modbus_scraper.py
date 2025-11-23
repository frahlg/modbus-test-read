import logging
import struct
from pymodbus.client import AsyncModbusTcpClient
from sungrow_config import SungrowConfig, SensorConfig

logger = logging.getLogger(__name__)

class ModbusScraper:
    def __init__(self, client: AsyncModbusTcpClient, config: SungrowConfig, slave_id=1):
        self.client = client
        self.config = config
        self.slave_id = slave_id
        
        # Full Blocks (Slow)
        self.full_input_blocks = self.config.get_read_blocks('input', max_gap=20, max_count=100)
        self.full_holding_blocks = self.config.get_read_blocks('holding', max_gap=20, max_count=100)
        
        # Fast Blocks (Fast)
        fast_blocks = self.config.get_fast_blocks()
        self.fast_input_blocks = fast_blocks['input']
        self.fast_holding_blocks = fast_blocks['holding']

    async def scrape(self):
        """
        Full scrape (Slow)
        """
        return await self._scrape_blocks(self.full_input_blocks, self.full_holding_blocks)

    async def scrape_fast(self):
        """
        Fast scrape (Critical registers only)
        """
        return await self._scrape_blocks(self.fast_input_blocks, self.fast_holding_blocks)

    async def _scrape_blocks(self, input_blocks, holding_blocks):
        raw_registers = {} # {address: val}

        # 1. Read Input Registers
        for start, count in input_blocks:
            try:
                rr = await self.client.read_input_registers(start, count=count, device_id=self.slave_id)
                if not rr.isError():
                    for i, val in enumerate(rr.registers):
                        raw_registers[start + i] = val
                else:
                    pass # Silently fail on individual blocks to keep speed
            except Exception:
                pass

        # 2. Read Holding Registers
        for start, count in holding_blocks:
            try:
                rr = await self.client.read_holding_registers(start, count=count, device_id=self.slave_id)
                if not rr.isError():
                    for i, val in enumerate(rr.registers):
                        raw_registers[start + i] = val
                else:
                    pass
            except Exception:
                pass

        # 3. Decode Sensors
        # Only decode sensors for which we have data
        results = {}
        for sensor in self.config.sensors:
            # Optimization: Check if start address exists before calling decode
            if sensor.address in raw_registers:
                val = self._decode_sensor(sensor, raw_registers)
                if val is not None:
                    results[sensor.unique_id] = val
        
        return results

    def _decode_sensor(self, sensor: SensorConfig, raw_data: dict):
        # Check if we have the registers
        addr = sensor.address
        
        # Determine needed registers
        length = 1
        if '32' in sensor.data_type: length = 2
        if '64' in sensor.data_type: length = 4
        if sensor.data_type == 'string': length = sensor.count
        
        regs = []
        for i in range(length):
            if (addr + i) not in raw_data:
                return None # Missing data
            regs.append(raw_data[addr + i])
            
        # Decode
        try:
            val = 0
            dt = sensor.data_type
            
            if dt == 'uint16':
                val = regs[0]
            
            elif dt == 'int16':
                val = regs[0]
                if val > 32767: val -= 65536
                
            elif dt == 'uint32':
                r1, r2 = regs
                if sensor.swap == 'word':
                     val = (r2 << 16) | r1 # Little Endian Words
                else:
                     val = (r1 << 16) | r2 # Big Endian Words
                     
            elif dt == 'int32':
                r1, r2 = regs
                if sensor.swap == 'word':
                     val = (r2 << 16) | r1
                else:
                     val = (r1 << 16) | r2
                if val > 2147483647: val -= 4294967296

            elif dt == 'string':
                # Decode string
                b_str = b''
                for r in regs:
                    b_str += struct.pack('>H', r)
                val = b_str.decode('ascii', errors='ignore').strip('\x00')
                return val # No scaling for strings

            # Apply Scale
            if sensor.scale != 1.0:
                val = float(val) * sensor.scale
                
                # Rounding (aesthetic)
                if isinstance(val, float):
                    val = round(val, 3)
            
            return val
            
        except Exception as e:
            return None
