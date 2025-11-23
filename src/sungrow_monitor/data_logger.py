import duckdb
import logging
import time
import json
from datetime import datetime
from sungrow_config import SungrowConfig, SensorConfig

logger = logging.getLogger(__name__)

class DataLogger:
    def __init__(self, db_path="sungrow_data.db", config: SungrowConfig = None):
        # Load config for DB path
        try:
             with open('config.json', 'r') as f:
                app_config = json.load(f)
                db_path = app_config['database']['path']
        except Exception:
            pass # Use default or passed arg

        self.db_path = db_path
        self.config = config
        self.conn = None
        self._init_db()

    def _init_db(self):
        self.conn = duckdb.connect(self.db_path)
        
        # Base schema
        # We use IF NOT EXISTS. 
        # Ideally we check if columns are missing and ALTER TABLE, 
        # but for now let's assume schema matches YAML or is created fresh.
        
        schema = ["timestamp TIMESTAMP", "annotation VARCHAR", "annotation_tags VARCHAR"]
        
        if self.config:
            for sensor in self.config.sensors:
                # Sanitize unique_id for SQL column name just in case
                col_name = self._sanitize_col_name(sensor.unique_id)
                # All values as DOUBLE for simplicity in analysis, or VARCHAR for strings
                if sensor.data_type == 'string':
                    col_type = "VARCHAR"
                else:
                    col_type = "DOUBLE"
                schema.append(f"{col_name} {col_type}")
        
        create_sql = f"CREATE TABLE IF NOT EXISTS readings ({', '.join(schema)})"
        try:
            self.conn.execute(create_sql)
            
            # Ensure columns exist (Naive migration)
            # Get existing columns
            existing_cols = [row[0] for row in self.conn.execute("DESCRIBE readings").fetchall()]
            
            for sensor in self.config.sensors:
                col_name = self._sanitize_col_name(sensor.unique_id)
                if col_name not in existing_cols:
                    logger.info(f"Adding new column: {col_name}")
                    if sensor.data_type == 'string':
                        ctype = "VARCHAR"
                    else:
                        ctype = "DOUBLE"
                    self.conn.execute(f"ALTER TABLE readings ADD COLUMN {col_name} {ctype}")
                    
        except Exception as e:
            logger.error(f"DB Init Error: {e}")

    def _sanitize_col_name(self, name):
        return name.replace(" ", "_").replace("-", "_").lower()

    def log(self, sensor_data: dict, annotation: str = None, tags: str = None):
        """
        sensor_data: dict {unique_id: value}
        """
        if not self.conn: return

        try:
            timestamp = datetime.now()
            
            # Build Insert
            # We rely on DuckDB's ability to handle named parameters or build dynamic SQL
            # Dynamic SQL is easier given the variable columns.
            
            cols = ["timestamp", "annotation", "annotation_tags"]
            vals = [timestamp, annotation, tags]
            
            for uid, val in sensor_data.items():
                col_name = self._sanitize_col_name(uid)
                cols.append(col_name)
                vals.append(val)
            
            # Construct placeholders
            placeholders = ["?"] * len(cols)
            sql = f"INSERT INTO readings ({', '.join(cols)}) VALUES ({', '.join(placeholders)})"
            
            self.conn.execute(sql, vals)
            
        except Exception as e:
            logger.error(f"Log Error: {e}")

    def export_parquet(self, filename="sungrow_export.parquet"):
        try:
            self.conn.execute(f"COPY readings TO '{filename}' (FORMAT PARQUET)")
            logger.info(f"Exported to {filename}")
            return True
        except Exception as e:
            logger.error(f"Export Error: {e}")
            return False
            
    def get_stats(self):
        try:
            res = self.conn.execute("SELECT COUNT(*) FROM readings").fetchone()
            count = res[0] if res else 0
            
            # Get DB size approx?
            return {"row_count": count, "status": "Connected"}
        except:
            return {"row_count": 0, "status": "Error"}

    def get_history(self, limit=60, col="sg_battery_power_raw"):
        try:
            # Using parameterized query for limit
            query = f"SELECT {col} FROM readings ORDER BY timestamp DESC LIMIT ?"
            res = self.conn.execute(query, [limit]).fetchall()
            # Return as list of values, reversed (Oldest -> Newest)
            values = [r[0] for r in res][::-1]
            return values
        except Exception as e:
            logger.error(f"Get History Error: {e}")
            return []

    def close(self):
        if self.conn:
            self.conn.close()
