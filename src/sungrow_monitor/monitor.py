import asyncio
import json
import logging
from datetime import datetime
from textual.app import App, ComposeResult
from textual.containers import Container
from textual.widgets import Header, Footer, Static, Button, Input, DataTable, Label, RichLog
from textual.widget import Widget
from rich.align import Align
from rich.panel import Panel
from rich.text import Text

# --- Custom Logging Handler ---

class TextualLogHandler(logging.Handler):
    def __init__(self, rich_log_widget):
        super().__init__()
        self.rich_log_widget = rich_log_widget
        self.setFormatter(logging.Formatter('%(name)s - %(message)s'))

    def emit(self, record):
        try:
            msg = self.format(record)
            if self.rich_log_widget.app.is_running:
                self.rich_log_widget.app.call_from_thread(
                    self.rich_log_widget.write, 
                    f"{datetime.now().strftime('%H:%M:%S')} - {msg}"
                )
        except Exception:
            self.handleError(record)

# --- Socket Client ---

class SocketClient:
    def __init__(self, host="127.0.0.1", port=8888):
        # Load config
        try:
            with open('config.json', 'r') as f:
                config = json.load(f)
                self.host = config['server']['host']
                self.port = config['server']['port']
                # Connect to localhost if host is 0.0.0.0 (server listening on all interfaces)
                if self.host == "0.0.0.0":
                    self.host = "127.0.0.1"
        except FileNotFoundError:
            self.host = host
            self.port = port
            
        self.reader = None
        self.writer = None
        self.connected = False

    async def connect(self):
        try:
            self.reader, self.writer = await asyncio.open_connection(self.host, self.port)
            self.connected = True
            return True
        except Exception as e:
            self.connected = False
            return False

    async def send_request(self, payload):
        if not self.connected:
            if not await self.connect():
                return None

        try:
            msg = json.dumps(payload) + "\n"
            self.writer.write(msg.encode())
            await self.writer.drain()
            
            data = await self.reader.readline()
            if not data:
                self.connected = False
                return None
                
            return json.loads(data.decode())
        except Exception:
            self.connected = False
            return None

    async def get_status(self):
        return await self.send_request({'type': 'GET_STATUS'})

    async def set_charge(self, power, limit):
        return await self.send_request({'type': 'SET_CHARGE', 'power': power, 'limit': limit})

    async def set_discharge(self, power, limit):
        return await self.send_request({'type': 'SET_DISCHARGE', 'power': power, 'limit': limit})

    async def set_auto(self):
        return await self.send_request({'type': 'SET_AUTO'})
        
    async def set_stop(self):
        return await self.send_request({'type': 'SET_STOP'})

    async def set_enforce(self, enabled):
        return await self.send_request({'type': 'SET_ENFORCE', 'enabled': enabled})
        
    async def annotate(self, text):
        return await self.send_request({'type': 'ANNOTATE', 'text': text})

# --- UI Components ---

class SafetyStatsWidget(Static):
    """
    Displays safety monitor stats instead of a large bar.
    """
    def update_status(self, current, limit, setpoint, is_unsafe, reason=""):
        status = "UNSAFE" if is_unsafe else "SAFE"
        color = "red" if is_unsafe else "green"
        
        content = f"""
[bold {color}]Status: {status}[/] | Limit: {limit} W | Current: {current} W | Set: {setpoint} W
Reason: {reason}
"""
        self.update(Panel(Align.center(content), title="Safety Monitor (Discharge)", border_style=color))

class PowerFlowWidget(Static):
    def update_flow(self, data):
        if not data:
            self.update(Panel("Waiting for server...", title="Power Flow"))
            return
        
        pv = data.get('pv', 0)
        load = data.get('load', 0)
        grid = data.get('grid', 0)
        bat = data.get('battery', 0)
        
        # Control Info
        ems_mode = data.get('ems_mode', 0)
        ems_cmd = data.get('ems_cmd', 0)
        ems_power = data.get('ems_power', 0)
        safe_limit = data.get('active_safe_limit', 0)

        # Colors & Text
        grid_c = "green" if grid > 0 else "red" if grid < 0 else "white"
        grid_dir = "--> Import" if grid > 0 else "<-- Export" if grid < 0 else "---"
        
        bat_c = "green" if bat > 0 else "red" if bat < 0 else "white"
        bat_dir = "--> Charge" if bat > 0 else "<-- Discharge" if bat < 0 else "Idle"

        # Enhanced ASCII Art
        art = f"""
 [yellow]PV[/yellow]: [bold]{pv} W[/bold]
    │
    ▼
 ┌─────┐  Mode: {ems_mode} Cmd: 0x{ems_cmd:02X}
 │ INV │  Set: {ems_power}W Limit: {safe_limit}W
 └─────┘  [{bat_c}]{bat_dir}[/{bat_c}] 
    │         [{bat_c}]BATTERY: {bat} W[/{bat_c}]
    │
    ├─────────────────> [blue]LOAD[/blue]: [bold]{load} W[/bold]
    │
    ▼
 [{grid_c}]GRID (PCC)[/]: [bold]{grid} W[/bold] [{grid_c}]{grid_dir}[/{grid_c}]
"""
        
        self.update(Align.center(art))

class StatsWidget(DataTable):
    def on_mount(self):
        self.add_column("Metric", key="Metric")
        self.add_column("Value", key="Value")
        # Initialize rows with keys
        self.add_row("System State", "Waiting...", key="sys_state")
        self.add_row("Running State", "Waiting...", key="run_state")
        self.add_row("Battery Voltage", "0.0 V", key="bat_voltage")
        self.add_row("Battery Current", "0.0 A", key="bat_current")
        self.add_row("Battery Power (60s)", "", key="sparkline")
        self.add_row("Battery SOC", "0.0 %", key="bat_soc")
        self.add_row("Battery Temp", "0.0 °C", key="bat_temp")
        self.add_row("Inverter Temp", "0.0 °C", key="inv_temp")
        self.add_row("Daily Charge", "0.0 kWh", key="bat_charge_daily")
        self.add_row("Daily Discharge", "0.0 kWh", key="bat_discharge_daily")
        self.add_row("Max SOC Limit", "0.0 %", key="max_soc")
        self.add_row("Min SOC Limit", "0.0 %", key="min_soc")
        self.add_row("BMS Max Charge", "0 A", key="bms_max_charge")
        self.add_row("BMS Max Discharge", "0 A", key="bms_max_discharge")
        self.add_row("Config Max Charge", "0 W", key="cfg_max_charge")
        self.add_row("Config Max Discharge", "0 W", key="cfg_max_discharge")
        self.add_row("Safe Limit (Active)", "0 W", key="active_safe_limit")
        self.add_row(" • Reason", "", key="safe_reason")
        self.add_row(" • Temp Limit", "0 A", key="safe_temp")
        self.add_row("Balance (Grid - Σ(Int) = 0)", "0 W", key="d_E")
        self.add_row("Refresh Rate", "0.0 Hz", key="refresh_rate")
        self.add_row("DB Readings", "0", key="db_count")
    
    def update_stats(self, data):
        if not data: return
        
        if not self.row_count:
            return

        try:
            sys_str = data.get('sys_state_str', 'Unknown')
            run_str = data.get('run_state_str', 'Unknown')
            sys_raw = data.get('sys_state_raw', 0)
            run_raw = data.get('run_state_raw', 0)
            
            self.update_cell("sys_state", "Value", f"{sys_str} (0x{sys_raw:04X})")
            self.update_cell("run_state", "Value", f"{run_str} (0x{run_raw:04X})")
            
            self.update_cell("bat_voltage", "Value", f"{data.get('bat_voltage',0):.1f} V")
            self.update_cell("bat_current", "Value", f"{data.get('bat_current',0):.1f} A")
            self.update_cell("bat_soc", "Value", f"{data.get('bat_soc',0):.1f} %")
            self.update_cell("bat_temp", "Value", f"{data.get('bat_temp',0):.1f} °C")
            self.update_cell("inv_temp", "Value", f"{data.get('inv_temp',0):.1f} °C")
            
            self.update_cell("bat_charge_daily", "Value", f"{data.get('bat_charge_daily',0):.1f} kWh")
            self.update_cell("bat_discharge_daily", "Value", f"{data.get('bat_discharge_daily',0):.1f} kWh")
            
            self.update_cell("max_soc", "Value", f"{data.get('max_soc',0):.1f} %")
            self.update_cell("min_soc", "Value", f"{data.get('min_soc',0):.1f} %")
            
            self.update_cell("bms_max_charge", "Value", f"{data.get('bms_max_charge_current',0)} A")
            self.update_cell("bms_max_discharge", "Value", f"{data.get('bms_max_discharge_current',0)} A")
            
            self.update_cell("cfg_max_charge", "Value", f"{data.get('cfg_max_charge_power',0)} W")
            self.update_cell("cfg_max_discharge", "Value", f"{data.get('cfg_max_discharge_power',0)} W")
            
            self.update_cell("active_safe_limit", "Value", f"{data.get('active_safe_limit', 0)} W")
            self.update_cell("safe_reason", "Value", f"{data.get('safe_reason', '')}")
            self.update_cell("safe_temp", "Value", f"{data.get('safe_temp_limit', 0)} A")

            self.update_cell("d_E", "Value", f"{data.get('d_E', 0)} W")
            self.update_cell("db_count", "Value", f"{data.get('db_count', 0)}")
            
            # Calculate Refresh Rate
            now = datetime.now().timestamp()
            if hasattr(self, 'last_update_time'):
                diff = now - self.last_update_time
                if diff > 0:
                    rate = 1.0 / diff
                    self.update_cell("refresh_rate", "Value", f"{rate:.1f} Hz")
            self.last_update_time = now
            
        except Exception:
            pass

# --- Main App ---

class SungrowMonitorApp(App):
    BINDINGS = [
        ("ctrl+c", "quit", "Quit"),
        ("q", "quit", "Quit"),
    ]
    
    CSS = """
    Screen {
        layout: grid;
        grid-size: 2 4;
        grid-rows: 3fr 1fr 1fr 1fr;
        grid-columns: 1fr 1fr;
    }
    
    #flow_container {
        row-span: 1;
        column-span: 1;
        border: solid blue;
        height: 100%;
    }
    
    #stats_container {
        row-span: 1;
        column-span: 1;
        border: solid green;
        height: 100%;
    }

    #safety_container {
        row-span: 1;
        column-span: 2;
        border: solid red;
        height: 100%;
    }

    #log_container {
        row-span: 1;
        column-span: 2;
        border: solid yellow;
        height: 100%;
    }

    #controls {
        row-span: 1;
        column-span: 2;
        height: auto;
        border: solid white;
        layout: horizontal;
        align: center middle;
        padding: 1;
    }
    
    .alert {
        background: $error 20%;
    }

    Button {
        margin: 0 1;
    }
    
    Input {
        width: 20;
        margin: 0 1;
    }
    
    Label {
        padding: 1;
        content-align: center middle;
    }
    """

    def __init__(self):
        super().__init__()
        self.client = SocketClient()
        self.polling_rate = 1.0
        self.timer = None
        self.last_enforce_state = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        
        with Container(id="flow_container"):
            yield PowerFlowWidget(id="flow")
        
        with Container(id="stats_container"):
            yield StatsWidget(id="stats")
            
        with Container(id="safety_container"):
            yield SafetyStatsWidget(id="safety_stats")
        
        with Container(id="log_container"):
            yield RichLog(id="log")
            
        with Container(id="controls"):
            yield Label("Power (W):")
            yield Input(placeholder="e.g. 500 or -500", id="power_input", type="text")
            yield Button("Self-Cons", id="btn_auto", variant="warning")
            yield Button("Enforce Limit: OFF", id="btn_enforce", variant="error")
            yield Label("Annotation:")
            yield Input(placeholder="e.g. Test 1", id="annotation_input", type="text")
            yield Label("Rate (Hz):")
            yield Input(placeholder="1.0", value="1.0", id="rate_input", type="number")
            yield Button("Quit", id="btn_quit", variant="primary")

        yield Footer()

    async def on_mount(self):
        self.title = "Sungrow Inverter Monitor (Client)"
        self.timer = self.set_interval(1.0 / self.polling_rate, self.poll_server)
        
        # Setup Logging
        log_widget = self.query_one("#log", RichLog)
        handler = TextualLogHandler(log_widget)
        logger = logging.getLogger("client")
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)
        
        self.log_msg("Client started. Connecting to server...")

    async def poll_server(self):
        res = await self.client.get_status()
        if res and res.get('status') == 'ok':
            data = res.get('data', {})
            self.query_one("#flow", PowerFlowWidget).update_flow(data)
            self.query_one("#stats", StatsWidget).update_stats(data)
            
            # Update Sparkline
            history = data.get('sparkline_battery', [])
            if history:
                 # Use fixed scale for better visualization (-6000 to 6000W)
                 self.query_one("#stats", StatsWidget).update_cell("sparkline", "Value", f"{self._render_sparkline(history, -6000, 6000)}")

            # Update Safety Stats
            battery_power = data.get('battery', 0)
            current_power = abs(battery_power) 
            safe_limit = data.get('active_safe_limit', 6000)
            ems_power = data.get('ems_power', 0) # Setpoint
            reason = data.get('safe_reason', '')
            
            is_unsafe = current_power > safe_limit
            
            safety_widget = self.query_one("#safety_stats", SafetyStatsWidget)
            safety_widget.update_status(current_power, safe_limit, ems_power, is_unsafe, reason)
            
            # Flash Screen if Unsafe
            if is_unsafe:
                self.screen.add_class("alert")
            else:
                self.screen.remove_class("alert")

            # Sync Enforce Button State
            enforce_active = data.get('enforce_safe_limit', False)
            if enforce_active != self.last_enforce_state:
                self.update_enforce_button(enforce_active)
                self.last_enforce_state = enforce_active
                
        else:
            self.query_one("#flow", PowerFlowWidget).update(Panel("Connection Lost", title="Error"))

    def _render_sparkline(self, data, min_v=-6000, max_v=6000):
        if not data: return "Waiting..."
        chars = " ▂▃▄▅▆▇█"
        
        # Filter None/Null
        data = [x for x in data if x is not None]
        if not data: return "No Data"
        
        # Fixed range span
        span = max_v - min_v
        if span <= 0: span = 1
        
        res = ""
        for x in data:
            # Clamp value within range
            val = max(min_v, min(max_v, x))
            
            # Normalize 0..7
            idx = int(((val - min_v) / span) * (len(chars) - 1))
            
            # Clamp index
            idx = max(0, min(len(chars)-1, idx))
            res += chars[idx]
        return res

    def update_enforce_button(self, active):
        btn = self.query_one("#btn_enforce", Button)
        if active:
            btn.label = "Enforce Limit: ON"
            btn.variant = "success"
        else:
            btn.label = "Enforce Limit: OFF"
            btn.variant = "error"

    async def on_button_pressed(self, event: Button.Pressed):
        btn_id = event.button.id
        
        if btn_id == "btn_quit":
            self.exit()
        
        elif btn_id == "btn_auto":
            res = await self.client.set_auto()
            self._log_response(res)

        elif btn_id == "btn_enforce":
            # Toggle
            new_state = not self.last_enforce_state
            res = await self.client.set_enforce(new_state)
            if res and res.get('status') == 'ok':
                self.last_enforce_state = new_state # Optimistic update
                self.update_enforce_button(new_state)
            self._log_response(res)

    async def on_input_submitted(self, event: Input.Submitted):
        input_id = event.input.id
        value = event.value
        
        if input_id == "power_input":
            try:
                power = int(value) if value else 0
                if power == 0:
                    res = await self.client.set_stop()
                elif power > 0:
                    res = await self.client.set_charge(power, 6000)
                else:
                    res = await self.client.set_discharge(abs(power), 6000)
                
                self._log_response(res)
            except ValueError:
                self.log_msg("Invalid power value")
            
            event.input.value = ""
            
        elif input_id == "annotation_input":
            res = await self.client.annotate(value)
            self._log_response(res)
            event.input.value = ""
            
        elif input_id == "rate_input":
            try:
                new_rate = float(value)
                if new_rate > 0:
                    self.polling_rate = new_rate
                    if self.timer: self.timer.stop()
                    self.timer = self.set_interval(1.0 / self.polling_rate, self.poll_server)
                    self.log_msg(f"Polling rate: {new_rate} Hz")
            except ValueError:
                pass

    def _log_response(self, res):
        if res:
            if res.get('status') == 'ok':
                self.log_msg(f"Success: {res.get('msg')}")
            else:
                self.log_msg(f"Error: {res.get('msg')}")
        else:
            self.log_msg("Error: No response from server")

    def log_msg(self, message):
        self.query_one("#log", RichLog).write(f"{datetime.now().strftime('%H:%M:%S')} - {message}")

if __name__ == "__main__":
    app = SungrowMonitorApp()
    app.run()
