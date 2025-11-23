import yaml
import logging
from dataclasses import dataclass
from typing import List, Dict, Optional

logger = logging.getLogger(__name__)

@dataclass
class SensorConfig:
    name: str
    unique_id: str
    address: int
    input_type: str  # 'input' or 'holding'
    data_type: str   # uint16, int16, uint32, etc.
    scale: float = 1.0
    unit: str = ""
    swap: str = "" # 'word' for 32-bit little endian words
    count: int = 1 # for strings

class SungrowConfig:
    def __init__(self, yaml_path="modbus-sungrow.yaml"):
        self.yaml_path = yaml_path
        self.sensors: List[SensorConfig] = []
        self.input_registers: List[SensorConfig] = []
        self.holding_registers: List[SensorConfig] = []
        self._parse_config()

    def _parse_config(self):
        try:
            with open(self.yaml_path, 'r') as f:
                class SafeLoaderIgnoreSecrets(yaml.SafeLoader):
                    pass

                def secret_constructor(loader, node):
                    return "SECRET_PLACEHOLDER"

                SafeLoaderIgnoreSecrets.add_constructor('!secret', secret_constructor)
                
                data = yaml.load(f, Loader=SafeLoaderIgnoreSecrets)
                
                if not data or 'modbus' not in data:
                    logger.error("Invalid YAML format: 'modbus' key missing")
                    return

                # Iterate through modbus list
                for entry in data['modbus']:
                    if 'sensors' in entry:
                        for s in entry['sensors']:
                            self._add_sensor(s)
                            
            # Sort registers by address for block optimization
            self.input_registers.sort(key=lambda x: x.address)
            self.holding_registers.sort(key=lambda x: x.address)
            
            logger.info(f"Parsed {len(self.sensors)} sensors ({len(self.input_registers)} input, {len(self.holding_registers)} holding)")
            
        except Exception as e:
            logger.error(f"Failed to parse YAML: {e}")

    def _add_sensor(self, s_data: dict):
        # Basic validation
        if 'address' not in s_data or 'name' not in s_data:
            return

        # Default scale
        scale = s_data.get('scale', 1.0)
        if isinstance(scale, str):
            try: scale = float(scale)
            except: scale = 1.0
            
        itype = s_data.get('input_type', 'input')
        
        sensor = SensorConfig(
            name=s_data['name'],
            unique_id=s_data.get('unique_id', s_data['name'].lower().replace(" ", "_")),
            address=s_data['address'],
            input_type=itype,
            data_type=s_data.get('data_type', 'uint16'),
            scale=scale,
            unit=s_data.get('unit_of_measurement', ""),
            swap=s_data.get('swap', ""),
            count=s_data.get('count', 1)
        )
        
        self.sensors.append(sensor)
        if itype == 'input':
            self.input_registers.append(sensor)
        elif itype == 'holding':
            self.holding_registers.append(sensor)

    def get_read_blocks(self, input_type='input', max_gap=10, max_count=100, whitelist_addresses=None):
        """
        Groups registers into optimal read blocks.
        If whitelist_addresses is provided, ONLY includes those registers.
        """
        all_registers = self.input_registers if input_type == 'input' else self.holding_registers
        if not all_registers: return []

        # Filter by whitelist if provided
        if whitelist_addresses:
            registers = [r for r in all_registers if r.address in whitelist_addresses]
        else:
            registers = all_registers

        if not registers: return []

        blocks = []
        current_start = registers[0].address
        reg_len = self._get_reg_length(registers[0])
        current_end = current_start + reg_len 

        for i in range(1, len(registers)):
            reg = registers[i]
            reg_len = self._get_reg_length(reg)
            gap = reg.address - current_end
            
            if gap > max_gap or (reg.address + reg_len - current_start) > max_count:
                blocks.append((current_start, current_end - current_start))
                current_start = reg.address
                current_end = reg.address + reg_len
            else:
                current_end = reg.address + reg_len
        
        blocks.append((current_start, current_end - current_start))
        return blocks

    def get_fast_blocks(self):
        """
        Returns optimized blocks for critical control/monitoring registers.
        Manually defined ranges to ensure speed.
        """
        # Diagnostic Block: 12999 - 13051 (covers System State, Power, Battery, EMS)
        # BMS Limits: 5634 - 5635
        # PV Power: 5016 (and surrounding voltages)
        
        # We define ranges of addresses we WANT.
        # The get_read_blocks will find the config sensors that fall in these ranges 
        # and group them optimally.
        
        # Actually, passing specific addresses is tedious. 
        # Let's just return manual blocks for the Scraper to use directly, 
        # OR return a list of addresses to whitelist.
        
        # Let's construct a whitelist of critical addresses from the ranges
        whitelist = set()
        
        # 1. Diagnostic & EMS (The big block)
        for i in range(12999, 13052): whitelist.add(i)
        
        # 2. BMS Limits
        whitelist.add(5634)
        whitelist.add(5635)

        # 2b. Meter Power
        whitelist.add(5600)
        
        # 3. PV / DC Power
        whitelist.add(5016)
        whitelist.add(5017)
        
        # 4. Inverter Temp
        whitelist.add(5007)
        
        # 5. Configuration Limits (33046, 33047) - Holding
        holding_whitelist = set()
        holding_whitelist.add(33046)
        holding_whitelist.add(33047)
        
        # 5b. SOC Limits (13057, 13058) - Holding
        holding_whitelist.add(13057)
        holding_whitelist.add(13058)
        
        # EMS Control registers are holding 13049-13051
        # Wait, 12999-13040 are INPUT registers. 
        # 13049-13051 are HOLDING registers.
        # 13000 range is messy in Sungrow.
        # The YAML says:
        # sg_system_state: 12999 (Input)
        # sg_ems_mode: 13049 (Holding)
        
        for i in range(13049, 13052): holding_whitelist.add(i)
        
        return {
            'input': self.get_read_blocks('input', whitelist_addresses=whitelist),
            'holding': self.get_read_blocks('holding', whitelist_addresses=holding_whitelist)
        }

    def _get_reg_length(self, sensor: SensorConfig):
        dt = sensor.data_type
        if '32' in dt: return 2
        if '64' in dt: return 4
        if dt == 'string': return sensor.count
        return 1
