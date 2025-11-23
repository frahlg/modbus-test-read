# Sungrow Inverter Monitor & Controller

A Python-based tool for monitoring and controlling Sungrow Hybrid Inverters via Modbus TCP. It features a client-server architecture with a terminal-based UI (TUI) and SQLite/DuckDB data logging.

## Features

-   **Real-time Monitoring**: View Power Flow, Battery Status, and System State.
-   **Control**: Set Charge/Discharge power, toggle Auto (Self-Consumption) mode, and Enforce Safety Limits.
-   **Safety Profiler**: Calculates safe charge/discharge limits based on Battery SOC, Temperature, and BMS limits to prevent oscillations and cut-offs.
-   **Data Logging**: Logs all Modbus registers to a local database (DuckDB) for analysis.
-   **Client-Server**:
    -   `server.py`: Handles Modbus connection, safety logic, and data logging.
    -   `monitor.py`: Lightweight TUI client (Textual) that connects to the server.

## Requirements

-   Python 3.11+
-   `uv` (Recommended for dependency management)
-   Dependencies: `pymodbus`, `textual`, `rich`, `duckdb`, `pyyaml`, `typer`

## Installation

1.  Clone the repository:
    ```bash
    git clone https://github.com/yourusername/sungrow-monitor.git
    cd sungrow-monitor
    ```

2.  Install dependencies using `uv`:
    ```bash
    uv sync
    ```

## Configuration

Edit `config.json` to match your setup:

```json
{
  "inverter": {
    "host": "192.168.1.10",  // IP of your Sungrow Inverter (WiNet-S dongle)
    "port": 502,
    "slave_id": 1,
    "timeout": 3
  },
  "server": {
    "host": "0.0.0.0",       // Listen on all interfaces
    "port": 8888
  },
  "database": {
    "path": "sungrow_data.db"
  }
}
```

## Usage

1.  **Start the Server** (in one terminal):
    ```bash
    uv run src/sungrow_monitor/server.py
    ```

2.  **Start the Client UI** (in another terminal):
    ```bash
    uv run src/sungrow_monitor/monitor.py
    ```

## Project Structure

-   `src/sungrow_monitor/`: Source code.
    -   `server.py`: Core backend service.
    -   `monitor.py`: TUI Client.
    -   `modbus_scraper.py`: High-performance Modbus scraping.
    -   `battery_profiler.py`: Safety logic implementation.
    -   `sungrow_controller.py`: Writes commands to the inverter.
    -   `data_logger.py`: Handles DuckDB logging.
-   `modbus-sungrow.yaml`: Register definitions (based on ESPHome/HA configs).
-   `config.json`: User configuration.

## License

[MIT License](LICENSE)


