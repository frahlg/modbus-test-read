import asyncio
import logging
from pymodbus.client import AsyncModbusTcpClient

# Configuration
HOST = "192.168.1.10"
PORT = 502
SLAVE_ID = 1  # Default Sungrow Slave ID
POLL_INTERVAL = 1.0  # Seconds

# Logging setup
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

def decode_u32(registers, swap_words=False):
    """Decodes a 32-bit unsigned integer from 2 registers."""
    if len(registers) != 2:
        return None
    r1, r2 = registers
    if swap_words:
        # Little Endian Word Order: R2 is MSW, R1 is LSW
        return (r2 << 16) | r1
    else:
        # Big Endian Word Order: R1 is MSW, R2 is LSW
        return (r1 << 16) | r2

def decode_s16(register):
    """Decodes a 16-bit signed integer."""
    val = register
    if val > 32767:
        val -= 65536
    return val

async def read_registers(client):
    """Reads specific registers from the inverter."""
    try:
        # 1. Device Type Code: Address 4999 (Input Register), 1 Register, U16
        rr_dev = await client.read_input_registers(4999, count=1, device_id=SLAVE_ID)
        if rr_dev.isError():
            logger.error(f"Error reading Device Type: {rr_dev}")
            dev_code = None
        else:
            dev_code = rr_dev.registers[0]

        # 2. Total DC Power: Address 5016 (Input Register), 2 Registers, U32
        rr_dc = await client.read_input_registers(5016, count=2, device_id=SLAVE_ID)
        if rr_dc.isError():
            logger.error(f"Error reading Total DC Power: {rr_dc}")
            total_dc_power = None
        else:
            total_dc_power = decode_u32(rr_dc.registers, swap_words=True)

        # 3. Phase A Voltage: Address 5018 (Input Register), 1 Register, U16, Scale 0.1
        rr_vol = await client.read_input_registers(5018, count=1, device_id=SLAVE_ID)
        if rr_vol.isError():
            logger.error(f"Error reading Phase A Voltage: {rr_vol}")
            phase_a_voltage = None
        else:
            phase_a_voltage = rr_vol.registers[0] * 0.1

        # 4. Diagnostic Block: Address 12999 - 13025 (27 registers)
        # Covers: System State(12999), Running State(13000), Load Power(13007), Export Power(13009),
        # Battery Charge(13011), Battery Voltage(13019), Battery Current(13020), Battery Power(13021), Battery Discharge(13025)
        rr_diag = await client.read_input_registers(12999, count=27, device_id=SLAVE_ID)
        
        if rr_diag.isError():
            logger.error(f"Error reading Diagnostic Block: {rr_diag}")
            sys_state = run_state = load_power = export_power = bat_charge = bat_vol = bat_cur = bat_pow = bat_discharge = None
        else:
            regs = rr_diag.registers
            # Offsets relative to 12999
            sys_state = regs[0]   # 12999
            run_state = regs[1]   # 13000
            
            # Load Power: 13007 (offset 8), S32, swap words
            # Registers at offset 8 and 9
            load_power = decode_u32(regs[8:10], swap_words=True) # Treated as U32 for now, check if S32 needed
            if load_power is not None and load_power > 2147483647: load_power -= 4294967296 # Manual S32 conversion

            # Export Power: 13009 (offset 10), S32, swap words
            export_power = decode_u32(regs[10:12], swap_words=True)
            if export_power is not None and export_power > 2147483647: export_power -= 4294967296

            # Daily Battery Charge: 13011 (offset 12), U16, scale 0.1
            bat_charge = regs[12] * 0.1

            # Battery Voltage: 13019 (offset 20), U16, scale 0.1
            bat_vol = regs[20] * 0.1

            # Battery Current: 13020 (offset 21), S16, scale 0.1
            bat_cur = decode_s16(regs[21]) * 0.1

            # Battery Power: 13021 (offset 22), S16
            bat_pow = decode_s16(regs[22])

            # Daily Battery Discharge: 13025 (offset 26), U16, scale 0.1
            bat_discharge = regs[26] * 0.1

        logger.info(
            f"Readings:\n"
            f"  DeviceType={dev_code}\n"
            f"  SystemState=0x{sys_state:04X}, RunningState=0x{run_state:04X}\n"
            f"  TotalDCPower={total_dc_power}W\n"
            f"  PhaseAVoltage={phase_a_voltage:.1f}V\n"
            f"  LoadPower={load_power}W, ExportPower={export_power}W\n"
            f"  Battery: {bat_pow}W ({bat_vol:.1f}V, {bat_cur:.1f}A)\n"
            f"  DailyCharge={bat_charge:.1f}kWh, DailyDischarge={bat_discharge:.1f}kWh"
        )

    except Exception as e:
        logger.error(f"Exception during read: {e}")

async def main():
    logger.info(f"Connecting to {HOST}:{PORT}...")
    client = AsyncModbusTcpClient(HOST, port=PORT)
    
    await client.connect()
    if not client.connected:
        logger.error("Failed to connect!")
        return

    logger.info("Connected. Starting poll loop...")
    
    try:
        while True:
            await read_registers(client)
            await asyncio.sleep(POLL_INTERVAL)
    except KeyboardInterrupt:
        logger.info("Stopping...")
    finally:
        client.close()
        logger.info("Disconnected.")

if __name__ == "__main__":
    asyncio.run(main())
