import asyncio
import logging
import json
import struct
import signal
from datetime import datetime
from pymodbus.client import AsyncModbusTcpClient
from sungrow_config import SungrowConfig
from modbus_scraper import ModbusScraper
from sungrow_controller import SungrowController
from data_logger import DataLogger
from battery_profiler import SungrowBatteryProfiler

from collections import deque

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("server")

SYSTEM_STATE_MAP = {
    0x0000: "Running", 0x0040: "Running",
    0x0410: "Off-grid Charge", 0x0200: "Update Failed", 0x0400: "Maintain mode",
    0x0800: "Forced mode", 0x1000: "Off-grid mode", 0x1111: "Un-Initialized",
    0x0010: "Initial Standby", 0x1200: "Initial Standby",
    0x1300: "Shutdown", 0x0002: "Shutdown",
    0x1400: "Standby", 0x0008: "Standby",
    0x1500: "Emergency Stop", 0x0004: "Emergency Stop",
    0x1600: "Startup", 0x0020: "Startup",
    0x1700: "AFCI self test shutdown", 0x1800: "Intelligent Station Building Status",
    0x1900: "Safe Mode", 0x2000: "Open Loop", 0x2501: "Restarting",
    0x4000: "External EMS mode", 0x4001: "Emergency Battery Charging",
    0x5500: "Fault", 0x0100: "Fault",
    0x8000: "Stop", 0x0001: "Stop",
    0x8100: "De-rating Running", 0x0080: "De-rating Running",
    0x8200: "Dispatch Run", 0x9100: "Warn Running",
}

def decode_running_state(val):
    states = []
    if val & 0x1: states.append("PV Gen")
    if val & 0x2: states.append("Bat Charge")
    if val & 0x4: states.append("Bat Discharge")
    if val & 0x10: states.append("Export")
    if val & 0x20: states.append("Import")
    return ", ".join(states) if states else "Idle"

class SungrowServer:
    def __init__(self, host="0.0.0.0", port=8888):
        # Load config
        with open('config.json', 'r') as f:
            self.app_config = json.load(f)
            
        self.host = self.app_config['server']['host']
        self.port = self.app_config['server']['port']
        self.config = SungrowConfig()
        self.modbus_client = None # Initialize in start()
        self.controller = None
        self.scraper = None
        self.data_logger = None
        self.profiler = SungrowBatteryProfiler()
        
        self.current_state = {}
        self.enforce_safe_limit = False
        self.polling_rate = 1.0
        self.running = True
        self.sparkline_history = deque(maxlen=60)
        
    async def start(self):
        # Setup signal handlers
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, lambda: asyncio.create_task(self.shutdown()))

        # Initialize components
        inv_config = self.app_config['inverter']
        self.modbus_client = AsyncModbusTcpClient(
            inv_config['host'], 
            port=inv_config['port']
        )
        await self.modbus_client.connect()
        self.controller = SungrowController(self.modbus_client, slave_id=1)
        self.scraper = ModbusScraper(self.modbus_client, self.config, slave_id=1)
        self.data_logger = DataLogger(config=self.config)
        
        logger.info(f"Server starting on {self.host}:{self.port}")
        
        # Start Modbus Loop
        self.modbus_task = asyncio.create_task(self.modbus_loop())
        
        # Start TCP Server
        self.server = await asyncio.start_server(
            self.handle_client, self.host, self.port
        )
        
        async with self.server:
            await self.server.serve_forever()

    async def shutdown(self):
        logger.info("Shutting down server...")
        self.running = False
        
        if hasattr(self, 'server') and self.server:
            self.server.close()
            await self.server.wait_closed()
            
        if hasattr(self, 'modbus_task'):
            self.modbus_task.cancel()
            try:
                await self.modbus_task
            except asyncio.CancelledError:
                pass
                
        if self.modbus_client:
            self.modbus_client.close()
            
        if self.data_logger:
            self.data_logger.close()
            
        logger.info("Shutdown complete.")
        asyncio.get_running_loop().stop()

    async def handle_client(self, reader, writer):
        addr = writer.get_extra_info('peername')
        logger.info(f"New connection from {addr}")
        
        try:
            while self.running:
                data = await reader.read(4096)
                if not data:
                    break
                
                try:
                    message = data.decode()
                    # Handle multiple newline-delimited JSONs if packed
                    for line in message.strip().split('\n'):
                        if not line: continue
                        command = json.loads(line)
                        response = await self.process_command(command)
                        writer.write((json.dumps(response) + '\n').encode())
                        await writer.drain()
                except json.JSONDecodeError:
                    logger.error(f"Invalid JSON from {addr}")
                except Exception as e:
                    logger.error(f"Error processing command: {e}")
                    
        except Exception as e:
            logger.error(f"Connection error with {addr}: {e}")
        finally:
            writer.close()
            logger.info(f"Connection closed {addr}")

    async def process_command(self, cmd):
        msg_type = cmd.get('type')
        
        if msg_type == 'GET_STATUS':
            return {'status': 'ok', 'data': self.current_state}
            
        elif msg_type == 'SET_CHARGE':
            power = cmd.get('power', 0)
            limit = cmd.get('limit', 6000)
            if self.controller:
                await self.controller.set_charge_mode(power, limit)
                return {'status': 'ok', 'msg': f'Charging at {power}W (Limit: {limit}W)'}
            return {'status': 'error', 'msg': 'Controller not initialized'}

        elif msg_type == 'SET_DISCHARGE':
            power = cmd.get('power', 0)
            limit = cmd.get('limit', 6000)
            if self.controller:
                await self.controller.set_discharge_mode(power, limit)
                return {'status': 'ok', 'msg': f'Discharging at {power}W (Limit: {limit}W)'}
            return {'status': 'error', 'msg': 'Controller not initialized'}

        elif msg_type == 'SET_AUTO':
            if self.controller:
                await self.controller.set_auto_mode()
                return {'status': 'ok', 'msg': 'Switched to Auto Mode'}
            return {'status': 'error', 'msg': 'Controller not initialized'}

        elif msg_type == 'SET_STOP':
            if self.controller:
                await self.controller.set_stop_mode()
                return {'status': 'ok', 'msg': 'Stopped'}
            return {'status': 'error', 'msg': 'Controller not initialized'}

        elif msg_type == 'SET_ENFORCE':
            enabled = cmd.get('enabled', False)
            self.enforce_safe_limit = enabled
            return {'status': 'ok', 'msg': f'Enforce Safe Limit: {enabled}'}
        
        elif msg_type == 'ANNOTATE':
             # Pass annotation to next log cycle
             self.pending_annotation = cmd.get('text', '')
             return {'status': 'ok', 'msg': 'Annotation received'}

        return {'status': 'error', 'msg': 'Unknown command'}

    async def modbus_loop(self):
        logger.info("Starting Modbus polling loop")
        while self.running:
            start_time = asyncio.get_event_loop().time()
            
            try:
                if self.scraper:
                    scraped_data = await self.scraper.scrape_fast()
                    if scraped_data:
                        self._process_data(scraped_data)
            except Exception as e:
                logger.error(f"Error in modbus loop: {e}")
            
            elapsed = asyncio.get_event_loop().time() - start_time
            sleep_time = max(0, (1.0 / self.polling_rate) - elapsed)
            await asyncio.sleep(sleep_time)

    def _process_data(self, scraped_data):
        # 1. Log to DB
        annotation = getattr(self, 'pending_annotation', None)
        if self.data_logger:
            self.data_logger.log(scraped_data, annotation=annotation)
        if annotation:
            self.pending_annotation = None

        # 2. Map to State (Logic from monitor.py)
        data = self._map_to_state(scraped_data)
        
        # Update Sparkline History (with signed battery power)
        self.sparkline_history.append(data.get('battery', 0))

        # 3. Calculate Limits
        self._calculate_limits(data)
        
        # 4. Enforce Limits
        if self.enforce_safe_limit:
            asyncio.create_task(self._enforce_limits(data))
            
        # 5. Add History (Sparkline data)
        data['sparkline_battery'] = list(self.sparkline_history)
            
        self.current_state = data

    def _map_to_state(self, s_data):
        def get(key): return s_data.get(key, 0)
        data = {}
        
        data['sys_state_raw'] = int(get('sg_system_state'))
        data['run_state_raw'] = int(get('sg_running_state'))
        
        data['load'] = get('sg_load_power')
        bat_p_raw = get('sg_battery_power_raw')
        
        run_state = data['run_state_raw']
        is_charging = (run_state & 0x2) > 0
        is_discharging = (run_state & 0x4) > 0
        
        if is_discharging and bat_p_raw > 0:
            bat_p_raw = -bat_p_raw
        elif is_charging and bat_p_raw < 0:
             bat_p_raw = abs(bat_p_raw)
             
        data['battery'] = bat_p_raw
        data['grid'] = get('sg_meter_active_power_raw') 
        data['pv'] = -1 * abs(get('sg_total_dc_power'))
        
        data['bat_voltage'] = get('sg_battery_voltage')
        data['bat_current'] = get('sg_battery_current')
        data['bat_soc'] = get('sg_battery_level')
        data['bat_temp'] = get('sg_battery_temperature')
        data['inv_temp'] = get('sg_inverter_temperature')
        
        data['max_soc'] = get('sg_max_soc')
        data['min_soc'] = get('sg_min_soc')
        
        data['bms_max_charge_current'] = get('sg_bms_max_charging_current')
        data['bms_max_discharge_current'] = get('sg_bms_max_discharging_current')
        
        data['bat_charge_daily'] = get('sg_daily_battery_charge')
        data['bat_discharge_daily'] = get('sg_daily_battery_discharge')

        data['d_E'] = data['grid'] - (data['pv'] + data['load'] + data['battery'])
        
        data['ems_mode'] = int(get('sg_ems_mode_selection_raw'))
        data['ems_cmd'] = int(get('sg_battery_forced_charge_discharge_cmd_raw'))
        data['ems_power'] = int(get('sg_battery_forced_charge_discharge_power'))
        
        data['cfg_max_charge_power'] = int(get('sg_battery_max_charge_power'))
        data['cfg_max_discharge_power'] = int(get('sg_battery_max_discharge_power'))
        
        # Add derived string states for UI
        data['sys_state_str'] = SYSTEM_STATE_MAP.get(data['sys_state_raw'], 'Unknown')
        data['run_state_str'] = decode_running_state(data['run_state_raw'])
        
        # Add DB Stats
        if self.data_logger:
             stats = self.data_logger.get_stats()
             data['db_count'] = stats.get('row_count', 0)
             
        data['enforce_safe_limit'] = self.enforce_safe_limit

        return data

    def _calculate_limits(self, data):
        current_charge_request = 0.0
        ems_mode = data.get('ems_mode', 0)
        ems_cmd = data.get('ems_cmd', 0)
        ems_power = data.get('ems_power', 0)
        
        if ems_mode == 2 and ems_cmd == 0xAA:
            current_charge_request = float(ems_power)
        
        charge_profiler_res = self.profiler.get_safe_charge_limit_watts(
            battery_voltage=data.get('bat_voltage', 0.0),
            battery_current=data.get('bat_current', 0.0),
            battery_temp=data.get('bat_temp', 0.0),
            bms_max_current=data.get('bms_max_charge_current', 0.0),
            soc=data.get('bat_soc', 0.0),
            current_charge_request_watts=current_charge_request
        )
        
        discharge_profiler_res = self.profiler.get_safe_discharge_limit_watts(
            battery_voltage=data.get('bat_voltage', 0.0),
            battery_current=data.get('bat_current', 0.0),
            battery_temp=data.get('bat_temp', 0.0),
            bms_max_discharge_current=data.get('bms_max_discharge_current', 0.0),
            soc=data.get('bat_soc', 0.0)
        )
        
        if isinstance(charge_profiler_res, dict):
            safe_charge_limit = charge_profiler_res['limit_watts']
            reason_charge = charge_profiler_res['reason']
            temp_limit_charge = charge_profiler_res['temp_limit_amps']
        else:
            safe_charge_limit = charge_profiler_res
            reason_charge = "BMS (Hardware)"
            temp_limit_charge = 0.0
            
        safe_discharge_limit = discharge_profiler_res['limit_watts']
        reason_discharge = discharge_profiler_res['reason']

        data['safe_charge_limit'] = safe_charge_limit
        data['safe_discharge_limit'] = safe_discharge_limit
        
        is_discharging = (data.get('run_state_raw', 0) & 0x4) > 0
        if is_discharging:
            data['active_safe_limit'] = safe_discharge_limit
            data['safe_reason'] = reason_discharge
            data['safe_temp_limit'] = 0.0
        else:
            data['active_safe_limit'] = safe_charge_limit
            data['safe_reason'] = reason_charge
            data['safe_temp_limit'] = temp_limit_charge
            
        if self.profiler._oscillation_penalty_active:
             data['oscillation_penalty'] = True

    async def _enforce_limits(self, data):
        ems_mode = data.get('ems_mode', 0)
        ems_cmd = data.get('ems_cmd', 0)
        ems_power = data.get('ems_power', 0)
        safe_charge_limit = data.get('safe_charge_limit', 6000)
        safe_discharge_limit = data.get('safe_discharge_limit', 6000)

        if ems_mode == 2 and ems_cmd == 0xAA:
             if ems_power > safe_charge_limit:
                 logger.info(f"SAFETY: reducing charge {ems_power}W -> {safe_charge_limit}W")
                 await self.controller.set_charge_mode(safe_charge_limit, safe_charge_limit)
             else:
                 await self.controller.set_charge_mode(ems_power, safe_charge_limit)
                 
        elif ems_mode == 2 and ems_cmd == 0xBB:
             if ems_power > safe_discharge_limit:
                 logger.info(f"SAFETY: reducing discharge {ems_power}W -> {safe_discharge_limit}W")
                 await self.controller.set_discharge_mode(safe_discharge_limit, safe_discharge_limit)
             else:
                 await self.controller.set_discharge_mode(ems_power, safe_discharge_limit)

if __name__ == "__main__":
    server = SungrowServer()
    try:
        asyncio.run(server.start())
    except (KeyboardInterrupt, RuntimeError):
        # Runtime Error can happen on loop stop
        pass

