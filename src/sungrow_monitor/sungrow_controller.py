import logging
from pymodbus.client import AsyncModbusTcpClient

logger = logging.getLogger(__name__)

class SungrowController:
    """
    Controls the Sungrow Inverter state and power flow.
    Implements "smart writing" to avoid bus flooding.
    """
    
    # Register Addresses
    REG_EMS_START = 13049         # Start of EMS block
    REG_EMS_MODE = 13049          # U16: 0=Auto, 2=Manual
    REG_EMS_CMD = 13050           # U16: 0xAA=Charge, 0xBB=Discharge, 0xCC=Stop
    REG_EMS_POWER = 13051         # U16: Target Power (W)
    
    REG_MAX_CHARGE_POWER = 33046  # U16: Max Charge Power (10W units)
    REG_MAX_DISCHARGE_POWER = 33047 # U16: Max Discharge Power (10W units)

    def __init__(self, client: AsyncModbusTcpClient, slave_id=1):
        self.client = client
        self.slave_id = slave_id
        # Cache to store known register values {address: value}
        self._cache = {}

    async def set_charge_mode(self, desired_watts: int, safe_limit_watts: int):
        """
        Enables Manual Charge Mode with a Safety Clamp.
        
        Flow:
        1. Write Safe Limit to Hardware Config (prevents surge).
        2. Write Mode, Cmd, and Target Power (contiguous block).
        """
        logger.info(f"CMD: Set Charge Mode -> Target: {desired_watts}W, Limit: {safe_limit_watts}W")
        
        # 1. Safety Clamp (Reg 33046)
        # Scale: Watts / 10
        limit_val = int(safe_limit_watts / 10)
        await self.smart_write(self.REG_MAX_CHARGE_POWER, limit_val)
        
        # 2. Set Mode, Cmd, Target (Reg 13049-13051)
        # Contiguous write is atomic and efficient
        ems_values = [
            2,              # EMS_MODE: Manual
            0xAA,           # FORCED_CMD: Charge
            int(desired_watts)   # TARGET_POWER: Watts
        ]
        
        await self.smart_write_block(self.REG_EMS_START, ems_values)

    async def set_discharge_mode(self, desired_watts: int, safe_limit_watts: int):
        """
        Enables Manual Discharge Mode with a Safety Clamp.
        
        Flow:
        1. Write Safe Limit to Hardware Config (prevents surge).
        2. Write Mode, Cmd, and Target Power.
        """
        logger.info(f"CMD: Set Discharge Mode -> Target: {desired_watts}W, Limit: {safe_limit_watts}W")
        
        # 1. Safety Clamp (Reg 33047) - Max Discharge Power
        # Scale: Watts / 10
        limit_val = int(safe_limit_watts / 10)
        await self.smart_write(self.REG_MAX_DISCHARGE_POWER, limit_val)
        
        # 2. Set Mode, Cmd, Target (Reg 13049-13051)
        # Contiguous write is atomic and efficient
        ems_values = [
            2,              # EMS_MODE: Manual
            0xBB,           # FORCED_CMD: Discharge
            int(desired_watts)   # TARGET_POWER: Watts
        ]
        
        await self.smart_write_block(self.REG_EMS_START, ems_values)

    async def set_auto_mode(self):
        """
        Reverts to Auto (Inverter Self-Consumption) Mode and resets limits.
        """
        logger.info("CMD: Set Auto Mode (Self-Consumption)")
        
        # 1. Reset EMS Mode to 0 (Self-consumption mode - default) - Reg 13049
        # YAML definition: 0 = Self-consumption, 2 = Forced mode
        # We also set Cmd to 0xCC (Stop) to ensure no forced command persists.
        ems_values = [0, 0xCC, 0] # Mode 0, Stop Cmd, 0 Power
        
        # Also ensure we clear the forced charge/discharge command registers if they stick.
        await self.smart_write_block(self.REG_EMS_START, ems_values)
        
        # 2. Reset Hardware Limits to Rated Max (e.g. 6000W -> 600 units)
        # Ensure both Charge and Discharge limits are opened up.
        await self.smart_write(self.REG_MAX_CHARGE_POWER, 600)
        await self.smart_write(self.REG_MAX_DISCHARGE_POWER, 600)

    async def set_stop_mode(self):
        """
        Stops forced charging/discharging but stays in Manual Mode with 0 power.
        """
        logger.info("CMD: Stop (Power 0)")
        # We stay in Mode 2 (Manual) but set Power to 0.
        # Cmd 0xCC (Stop) or just 0 power?
        # User said "setting to power 0 nothing happens".
        # If we are in Mode 2, Cmd 0xAA (Charge) and Power 0, it might just Idle.
        # Let's try explicitly setting Stop Cmd 0xCC if available, OR just 0 watts.
        # Safest: Mode 2, Cmd 0xCC (Stop), Power 0.
        ems_values = [2, 0xCC, 0] 
        await self.smart_write_block(self.REG_EMS_START, ems_values)

    async def smart_write(self, address, value):
        """
        Writes a single register ONLY if the value has changed.
        Reads the register first if not in cache.
        """
        # 1. Check Cache
        if self._cache.get(address) == value:
            return True # No change needed
        
        # 2. If not in cache, Read current value (Safety check)
        # Alternatively, we could force write if not in cache, 
        # but reading first ensures we don't write identical values 
        # if the device changed outside our control.
        current_val = await self._read_register(address)
        if current_val == value:
            self._cache[address] = value
            return True
            
        # 3. Write
        rr = await self.client.write_register(address, value, device_id=self.slave_id)
        if not rr.isError():
            self._cache[address] = value
            logger.debug(f"Write Success: Reg {address} = {value}")
            return True
        else:
            logger.error(f"Write Failed: Reg {address} = {value}")
            return False

    async def smart_write_block(self, start_address, values):
        """
        Writes a block of registers ONLY if ANY value has changed.
        """
        # 1. Check Cache for all
        all_match = True
        for i, val in enumerate(values):
            addr = start_address + i
            if self._cache.get(addr) != val:
                all_match = False
                break
        
        if all_match:
            return True # No change needed

        # 2. Read current block to verify (Optimistic skipping: if cache missing, assume diff)
        # Ideally we read the block to confirm.
        count = len(values)
        current_vals = await self._read_block(start_address, count)
        
        if current_vals == values:
             # Update cache just in case
             for i, val in enumerate(values):
                 self._cache[start_address + i] = val
             return True

        # 3. Write Block
        rr = await self.client.write_registers(start_address, values, device_id=self.slave_id)
        if not rr.isError():
            for i, val in enumerate(values):
                self._cache[start_address + i] = val
            logger.debug(f"Write Block Success: Reg {start_address} -> {values}")
            return True
        else:
            logger.error(f"Write Block Failed: Reg {start_address} -> {values}")
            return False

    async def _read_register(self, address):
        rr = await self.client.read_holding_registers(address, count=1, device_id=self.slave_id)
        if not rr.isError():
            return rr.registers[0]
        return None

    async def _read_block(self, address, count):
        rr = await self.client.read_holding_registers(address, count=count, device_id=self.slave_id)
        if not rr.isError():
            return rr.registers
        return None

