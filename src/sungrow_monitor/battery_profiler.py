import logging

# Configure logging
logger = logging.getLogger(__name__)
# Library code should not add handlers by default. 
# The application using this class is responsible for configuring logging.


class SungrowBatteryProfiler:
    """
    Calculates a Safe Dynamic Power Limit for Sungrow/SBR batteries 
    to prevent charging oscillation ("Death Wobble") in cold weather.
    """
    
    def __init__(self):
        # State for oscillation detection
        self._oscillation_counter = 0
        self._last_calculated_limit = 0
        self._last_calculated_discharge_limit = 0
        self._oscillation_penalty_active = False
        
        # Configuration for oscillation detection
        self.OSCILLATION_THRESHOLD_COUNT = 3
        self.ZERO_POWER_THRESHOLD_WATTS = 100  # Below this considered 0W (noise floor)
        self.MIN_REQUEST_THRESHOLD_WATTS = 500 # Minimum request to consider for oscillation check
    
    def get_safe_charge_limit_watts(self, 
                                  battery_voltage: float, 
                                  battery_current: float, 
                                  battery_temp: float, 
                                  bms_max_current: float, 
                                  soc: float,
                                  current_charge_request_watts: float = 0.0) -> dict:
        """
        Calculates the safe charge limit in Watts based on temperature curves
        and hardware limits.
        
        Args:
            ...
            current_charge_request_watts: The power we are currently trying to push (e.g. EMS Setpoint).
                                          Used to validate if lack of power is a fault (oscillation) or just idle.
        """
        
        # 1. Calculate Hardware Limit
        # This is the theoretical max power the BMS claims it can take
        hardware_limit_watts = battery_voltage * bms_max_current
        
        # 2. Calculate Software Limit (Temperature Derating)
        software_max_current = self._get_temp_derated_current(battery_temp, bms_max_current)
        software_limit_watts = battery_voltage * software_max_current
        
        # 3. Determine Base Limit
        # Take the stricter of the two limits
        raw_limit_watts = min(hardware_limit_watts, software_limit_watts)
        
        limit_reason = "Normal"
        if software_limit_watts < hardware_limit_watts:
            limit_reason = f"Temp Derating ({software_max_current}A)"
        
        # 4. Check for Oscillation
        # Calculate actual power (approximate)
        actual_power_watts = battery_voltage * battery_current
        
        # Oscillation detection logic:
        # Only run check if we are actively TRYING to charge (Request > Min Threshold).
        # If we request X Watts, but actual is near 0, and the Safe Limit would allow X, 
        # then the battery might be tripping.
        
        is_charging_active = current_charge_request_watts > self.MIN_REQUEST_THRESHOLD_WATTS
        
        if (is_charging_active and 
            self._last_calculated_limit > self.MIN_REQUEST_THRESHOLD_WATTS and 
            abs(actual_power_watts) < self.ZERO_POWER_THRESHOLD_WATTS):
            self._oscillation_counter += 1
            logger.warning(f"Oscillation detection: Request {current_charge_request_watts:.0f}W -> Actual {actual_power_watts:.0f}W (Count: {self._oscillation_counter})")
        else:
            # Reset counter if we see successful power flow OR if we aren't trying to charge.
            # Note: We only reset if we are NOT suspicious. 
            # If we are idle (request=0), we shouldn't necessarily clear the history immediately if it was wobbling 1s ago?
            # But simple logic: if request is 0, we are stable.
            
            # Optimization: Only log reset if it was counting
            if self._oscillation_counter > 0:
                # If we are charging successfully (Actual > 0), reset.
                # If we stopped requesting (Request < Min), reset.
                if abs(actual_power_watts) > self.ZERO_POWER_THRESHOLD_WATTS or not is_charging_active:
                     logger.info("Oscillation counter reset (normal operation or idle).")
                     self._oscillation_counter = 0
                     self._oscillation_penalty_active = False
            
            # Ensure we clear active penalty if we are running fine now
            if self._oscillation_penalty_active and abs(actual_power_watts) > self.ZERO_POWER_THRESHOLD_WATTS:
                 self._oscillation_penalty_active = False
                 self._oscillation_counter = 0

        # Apply Oscillation Penalty
        final_limit_watts = raw_limit_watts
        
        if self._oscillation_counter > self.OSCILLATION_THRESHOLD_COUNT:
            self._oscillation_penalty_active = True
            
        if self._oscillation_penalty_active:
            penalty_factor = 0.5
            final_limit_watts *= penalty_factor
            limit_reason = "Oscillation Penalty (50%)"
            logger.warning(f"OSCILLATION DETECTED! Applying 50% penalty. Limit reduced from {raw_limit_watts:.0f}W to {final_limit_watts:.0f}W")

        # Update state for next run
        self._last_calculated_limit = final_limit_watts
        
        # Logging the decision
        log_msg = (
            f"Decision: Temp={battery_temp:.1f}C -> SoftLimit={software_max_current}A. "
            f"BMS={bms_max_current}A. "
            f"Final Limit={int(final_limit_watts)}W "
            f"(HW={int(hardware_limit_watts)}W, SW={int(software_limit_watts)}W)"
        )
        logger.info(log_msg)
        
        return {
            "limit_watts": int(final_limit_watts),
            "reason": limit_reason,
            "temp_limit_amps": software_max_current,
            "oscillation_active": self._oscillation_penalty_active,
            "hardware_limit_watts": int(hardware_limit_watts),
            "software_limit_watts": int(software_limit_watts)
        }

    def get_safe_discharge_limit_watts(self, 
                                     battery_voltage: float, 
                                     battery_current: float, 
                                     battery_temp: float, 
                                     bms_max_discharge_current: float, 
                                     soc: float) -> dict:
        """
        Calculates safe discharge limit. 
        Less aggressive temperature derating than charge, but respects BMS limits.
        """
        # 1. Hardware Limit (BMS)
        hardware_limit_watts = battery_voltage * bms_max_discharge_current
        
        # 2. Temp Derating (Simple curve for now)
        # Discharge is usually fine until very low temps.
        # -20C to 0C: Derate linearly or step?
        # < -20C: 0
        # >= 0C: Full (Trust BMS)
        
        if battery_temp < -20:
            temp_max_current = 0.0
        elif battery_temp < 0:
            temp_max_current = 10.0 # Conservative 10A in freezing
        else:
            temp_max_current = bms_max_discharge_current
            
        software_limit_watts = battery_voltage * temp_max_current
        
        final_limit_watts = min(hardware_limit_watts, software_limit_watts)
        
        # Update state
        self._last_calculated_discharge_limit = final_limit_watts

        reason = "Normal"
        if software_limit_watts < hardware_limit_watts:
            reason = f"Temp Derating ({temp_max_current}A)"
            
        return {
            "limit_watts": int(final_limit_watts),
            "reason": reason,
            "hardware_limit_watts": int(hardware_limit_watts)
        }

    def _get_temp_derated_current(self, temp: float, bms_max: float) -> float:
        """
        Returns the max allowed current based on temperature (conservative curve).
        
        Curve:
        * < 5°C: Max 2 Amps
        * 5°C - 12°C: Max 6 Amps
        * 12°C - 18°C: Max 12 Amps
        * 18°C - 25°C: Max 20 Amps
        * > 25°C: Trust BMS
        """
        if temp < 5:
            return 2.0
        elif 5 <= temp < 12:
            return 6.0
        elif 12 <= temp < 18:
            return 12.0
        elif 18 <= temp < 25:
            return 20.0
        else:
            # > 25C, trust the BMS but don't exceed what it says
            return bms_max

if __name__ == "__main__":
    # Configure logging for standalone execution
    handler = logging.StreamHandler()
    formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

    # Simple test harness
    profiler = SungrowBatteryProfiler()
    
    print("--- Test 1: Normal Operation (20C) ---")
    result = profiler.get_safe_charge_limit_watts(
        battery_voltage=200.0,
        battery_current=10.0,
        battery_temp=20.0,
        bms_max_current=50.0,
        soc=50.0
    )
    print(result)
    
    print(f"\n--- Test 2: Cold Weather (15C - Critical Range) ---")
    # Expecting Max 12A -> 200V * 12A = 2400W
    result = profiler.get_safe_charge_limit_watts(
        battery_voltage=200.0,
        battery_current=10.0,
        battery_temp=15.0,
        bms_max_current=29.0, # BMS asking for 29A
        soc=50.0
    )
    print(result)
    
    print(f"\n--- Test 3: Oscillation Simulation ---")
    # First pass: Set a limit
    profiler.get_safe_charge_limit_watts(200, 0, 10, 29, 50)
    # Cycle 1: We asked for power (limit > 500), but got 0 actual
    profiler.get_safe_charge_limit_watts(200, 0, 10, 29, 50)
    # Cycle 2
    profiler.get_safe_charge_limit_watts(200, 0, 10, 29, 50)
    # Cycle 3
    profiler.get_safe_charge_limit_watts(200, 0, 10, 29, 50)
    # Cycle 4 - Should trigger penalty
    result = profiler.get_safe_charge_limit_watts(200, 0, 10, 29, 50)
    print(result)

