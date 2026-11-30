"""Constants for the Heat Pump Optimizer integration."""

DOMAIN = "heatpump_optimizer"
VERSION = "0.7.3"
PLATFORMS = ["sensor", "binary_sensor", "switch"]
DEVICE_MANUFACTURER = "negative-video"

# Config keys
CONF_MONITOR_ONLY = "monitor_only"
CONF_CLIMATE_ENTITY = "climate_entity"
CONF_WEATHER_ENTITY = "weather_entity"
CONF_INITIALIZATION_MODE = "initialization_mode"
CONF_MODEL_IMPORT_DATA = "model_import_data"
CONF_COMFORT_COOL_MIN = "comfort_cool_min"
CONF_COMFORT_COOL_MAX = "comfort_cool_max"
CONF_COMFORT_HEAT_MIN = "comfort_heat_min"
CONF_COMFORT_HEAT_MAX = "comfort_heat_max"
CONF_SAFETY_COOL_MAX = "safety_cool_max"
CONF_SAFETY_HEAT_MIN = "safety_heat_min"
CONF_OCCUPANCY_ENTITY = "occupancy_entity"

# Initialization modes
INIT_MODE_LEARNING = "learning"
INIT_MODE_IMPORT = "import"

# Savings tracking config keys (optional — configured via options flow)
CONF_CO2_ENTITY = "co2_entity"
CONF_ELECTRICITY_RATE_ENTITY = "electricity_rate_entity"
CONF_ELECTRICITY_FLAT_RATE = "electricity_flat_rate"
CONF_HVAC_POWER_ENTITY = "hvac_power_entity"
CONF_HVAC_POWER_DEFAULT_WATTS = "hvac_power_default_watts"
CONF_CARBON_WEIGHT = "carbon_weight"
CONF_COST_WEIGHT = "cost_weight"

# HVAC system physical specs (user-provided priors for cold-start)
CONF_HOME_SQFT = "home_sqft"
CONF_HVAC_TONNAGE = "hvac_tonnage"
CONF_HVAC_SEER = "hvac_seer"
CONF_AUX_HEAT_TYPE = "aux_heat_type"
CONF_AUX_HEAT_KW = "aux_heat_kw"
# Twin reference hold (TWIN_STATS_SPEC 4.1): the fixed setpoints the
# "vs holding 72" figure compares against.
CONF_TWIN_REFERENCE_HEAT_F = "twin_reference_heat_f"
CONF_TWIN_REFERENCE_COOL_F = "twin_reference_cool_f"
DEFAULT_TWIN_REFERENCE_F = 72.0

# Defaults — comfort optimization range (where the optimizer works when home)
DEFAULT_COMFORT_COOL_MIN = 72.0
DEFAULT_COMFORT_COOL_MAX = 78.0  # wider band = more savings opportunity
DEFAULT_COMFORT_HEAT_MIN = 62.0
DEFAULT_COMFORT_HEAT_MAX = 70.0

# Defaults — safety limits (absolute guardrails, never exceeded)
DEFAULT_SAFETY_COOL_MAX = 90.0
DEFAULT_SAFETY_HEAT_MIN = 45.0

DEFAULT_REOPTIMIZE_INTERVAL_HOURS = 4
DEFAULT_FORECAST_DEVIATION_THRESHOLD = 5.0  # °F
DEFAULT_OVERRIDE_GRACE_PERIOD_HOURS = 2
DEFAULT_STALE_FORECAST_HOURS = 6
DEFAULT_UPDATE_INTERVAL_MINUTES = 5
DEFAULT_HVAC_POWER_WATTS = 3500  # typical heat pump cooling draw; overridden by tonnage+SEER if provided
DEFAULT_FAN_ONLY_WATTS = 300  # blower fan only, no compressor

# Mode-aware power estimation (optional overrides for when no power sensor exists)
CONF_COOLING_WATTS = "cooling_watts"
CONF_HEATING_WATTS = "heating_watts"
DEFAULT_AUX_HEAT_TYPE = "unknown"
AUX_HEAT_TYPES = ["none", "electric_strip", "gas", "oil", "unknown"]
DEFAULT_CARBON_WEIGHT = 0.0
DEFAULT_COST_WEIGHT = 0.0

# Configurable behavior parameters
CONF_OVERRIDE_GRACE_PERIOD_HOURS = "override_grace_period_hours"
CONF_OPTIMIZATION_AGGRESSIVENESS = "optimization_aggressiveness"
CONF_REOPTIMIZE_INTERVAL_HOURS = "reoptimize_interval_hours"
CONF_AWAY_COMFORT_DELTA = "away_comfort_delta"
CONF_MAX_SETPOINT_CHANGE_PER_HOUR = "max_setpoint_change_per_hour"
CONF_THERMOSTAT_DEADBAND = "thermostat_deadband"
CONF_DWELL_TIME_MINUTES = "dwell_time_minutes"

DEFAULT_AWAY_COMFORT_DELTA = 4.0
DEFAULT_MAX_SETPOINT_CHANGE_PER_HOUR = 4.0
DEFAULT_THERMOSTAT_DEADBAND = 0.5  # °F
DEFAULT_DWELL_TIME_MINUTES = 15  # minutes between setpoint writes

# Aggressiveness presets
AGGRESSIVENESS_CONSERVATIVE = "conservative"
AGGRESSIVENESS_BALANCED = "balanced"
AGGRESSIVENESS_AGGRESSIVE = "aggressive"
DEFAULT_AGGRESSIVENESS = AGGRESSIVENESS_BALANCED

# Optimizer phases
PHASE_PRE_COOLING = "pre-cooling"
PHASE_PRE_HEATING = "pre-heating"
PHASE_COASTING = "coasting"
PHASE_MAINTAINING = "maintaining"
PHASE_PAUSED = "paused"
PHASE_SAFE_MODE = "safe_mode"
PHASE_IDLE = "idle"
PHASE_LEARNING = "learning"

# Storage keys
STORAGE_KEY = f"{DOMAIN}_data"
STORAGE_VERSION = 1

DEFAULT_MODEL_CONFIDENCE_THRESHOLD = 0.5  # fall back to static model below this

# Graduated activation tiers
# Conservative: wider comfort bands, no aggressive pre-conditioning
# Standard: normal operation with full optimization
# Confident: aggressive pre-conditioning and rate arbitrage
ACTIVATION_TIER_LEARNING = "learning"  # not yet activated
ACTIVATION_TIER_CONSERVATIVE = "conservative"  # early activation with guardrails
ACTIVATION_TIER_STANDARD = "standard"  # full optimization
ACTIVATION_TIER_CONFIDENT = "confident"  # aggressive strategies enabled

# Conservative mode activates when:
# - Baseline is captured (7 days)
# - Passive drift profiler confidence >= 70%
# - At least 30 HVAC observations in the current mode
CONSERVATIVE_DRIFT_CONFIDENCE = 0.7
CONSERVATIVE_MIN_MODE_OBS = 30
# Comfort band widening in conservative mode (°F added to each side)
CONSERVATIVE_COMFORT_BUFFER = 1.0

# Coefficient calibration (slow outer-loop adaptation of physics coefficients)
CONF_CALIBRATION_ENABLED = "calibration_enabled"

# HA event types
EVENT_OPTIMIZATION_COMPLETE = f"{DOMAIN}_optimization_complete"
EVENT_OVERRIDE_DETECTED = f"{DOMAIN}_override_detected"
EVENT_MODE_CHANGED = f"{DOMAIN}_mode_changed"
EVENT_MODEL_ALERT = f"{DOMAIN}_model_alert"
EVENT_SAFE_MODE_ENTERED = f"{DOMAIN}_safe_mode_entered"
EVENT_DISTURBED = f"{DOMAIN}_disturbed"
EVENT_CONFIDENCE_REACHED = f"{DOMAIN}_confidence_reached"
EVENT_ACCURACY_TIER_CHANGED = f"{DOMAIN}_accuracy_tier_changed"
EVENT_BASELINE_COMPLETE = f"{DOMAIN}_baseline_complete"

# Demand response
CONF_DEMAND_RESPONSE_ENTITY = "demand_response_entity"
DEFAULT_DEMAND_RESPONSE_DELTA_F = 3.0

# Time-of-use rate schedule
# Format: list of {"days": [0-6], "start_hour": int, "end_hour": int, "rate": float}
CONF_TOU_SCHEDULE = "tou_schedule"

# Environmental sensors (all optional — sensor slots)
CONF_OUTDOOR_TEMP_ENTITIES = "outdoor_temp_entities"
CONF_OUTDOOR_HUMIDITY_ENTITIES = "outdoor_humidity_entities"
CONF_WIND_SPEED_ENTITY = "wind_speed_entity"
CONF_SOLAR_IRRADIANCE_ENTITY = "solar_irradiance_entity"
CONF_UV_INDEX_ENTITY = "uv_index_entity"
CONF_BAROMETRIC_PRESSURE_ENTITY = "barometric_pressure_entity"
CONF_SUN_ENTITY = "sun_entity"

# Indoor sensors (all optional)
CONF_INDOOR_TEMP_ENTITIES = "indoor_temp_entities"
CONF_INDOOR_HUMIDITY_ENTITIES = "indoor_humidity_entities"

# Door/window contact sensors (optional — for infiltration modeling)
CONF_DOOR_WINDOW_ENTITIES = "door_window_entities"

# Buffer zone temperature sensors (optional — for boundary heat transfer)
CONF_ATTIC_TEMP_ENTITY = "attic_temp_entity"
CONF_CRAWLSPACE_TEMP_ENTITY = "crawlspace_temp_entity"

# Aux heat override (optional — for thermostats that don't report aux heat)
CONF_AUX_HEAT_OVERRIDE_ENTITY = "aux_heat_override_entity"

# Duct-based aux heat detection (optional — supply air temp sensor)
CONF_DUCT_TEMP_ENTITY = "duct_temp_entity"
DEFAULT_DUCT_AUX_THRESHOLD_F = 110.0  # absolute supply temp = aux heat
DEFAULT_DUCT_AUX_RATE_THRESHOLD_F = 100.0  # supply temp requiring rate check
DEFAULT_DUCT_AUX_RATE_MIN = 3.0  # F/min rise rate = aux heat

# Occupancy (multi-entity, replaces singular CONF_OCCUPANCY_ENTITY)
CONF_OCCUPANCY_ENTITIES = "occupancy_entities"
CONF_OCCUPANCY_DEBOUNCE_MINUTES = "occupancy_debounce_minutes"

# Energy/solar (all optional)
CONF_SOLAR_PRODUCTION_ENTITY = "solar_production_entity"
CONF_GRID_IMPORT_ENTITY = "grid_import_entity"
CONF_SOLAR_EXPORT_RATE_ENTITY = "solar_export_rate_entity"

# Solar panel specifications (all optional — for deriving irradiance from production)
CONF_SOLAR_PANEL_AREA = "solar_panel_area"  # total panel area (stored in m²)
CONF_SOLAR_PANEL_COUNT = "solar_panel_count"  # number of panels
CONF_SOLAR_PANEL_AREA_EACH = "solar_panel_area_each"  # per-panel area (stored in m²)
CONF_SOLAR_PANEL_EFFICIENCY = "solar_panel_efficiency"  # 0.05–0.35
DEFAULT_SOLAR_PANEL_EFFICIENCY = 0.20

# Sensor slot defaults
DEFAULT_SUN_ENTITY = "sun.sun"
DEFAULT_OCCUPANCY_DEBOUNCE_MINUTES = 5
# Home Assistant only rewrites a state when the value changes, so a quiet
# sensor in a steady room looks exactly like a dead one. Many sensors report
# every 15 minutes and can sit on one value for an hour or more; dropping
# them sooner makes the averaged temperature step as they come and go.
# Sensors that are actually offline report unavailable and are skipped.
DEFAULT_SENSOR_STALE_MINUTES = 180

# Calendar-based occupancy scheduling
CONF_CALENDAR_ENTITY = "calendar_entity"  # singular (backward compat)
CONF_CALENDAR_ENTITIES = "calendar_entities"  # plural (preferred)
CONF_CALENDAR_HOME_KEYWORDS = "calendar_home_keywords"
CONF_CALENDAR_AWAY_KEYWORDS = "calendar_away_keywords"
CONF_CALENDAR_DEFAULT_MODE = "calendar_default_mode"
CONF_PRECONDITIONING_BUFFER_MINUTES = "preconditioning_buffer_minutes"
DEFAULT_CALENDAR_HOME_KEYWORDS = ["WFH", "Work from Home", "Home", "Remote"]
DEFAULT_CALENDAR_AWAY_KEYWORDS = ["Office", "In-Person", "On-Site", "Work"]
DEFAULT_CALENDAR_DEFAULT_MODE = "home"
DEFAULT_PRECONDITIONING_BUFFER_MINUTES = 15

# Departure-aware pre-conditioning (optional, refines calendar-based plan)
CONF_DEPARTURE_ZONE = "departure_zone"  # singular (backward compat)
CONF_DEPARTURE_ZONES = "departure_zones"  # deprecated plural (replaced by profiles)
CONF_TRAVEL_TIME_SENSOR = "travel_time_sensor"  # singular (backward compat)
CONF_TRAVEL_TIME_SENSORS = "travel_time_sensors"  # deprecated plural (replaced by profiles)
CONF_DEPARTURE_TRIGGER_WINDOW_MINUTES = "departure_trigger_window_minutes"
DEFAULT_DEPARTURE_TRIGGER_WINDOW_MINUTES = 60

# Departure profiles — pairs each person with their departure zone + travel sensor
# Stored as JSON string: [{"person": "person.x", "zone": "zone.y", "travel_sensor": "sensor.z"}, ...]
CONF_DEPARTURE_PROFILES = "departure_profiles"

# Auxiliary appliances — appliances that impact the thermal envelope (e.g., HPWH, dryer)
# Stored as JSON string: [{"id": "hpwh", "name": "...", "state_entity": "...", ...}, ...]
CONF_AUXILIARY_APPLIANCES = "auxiliary_appliances"

# Calendar/pre-conditioning events
EVENT_PRECONDITIONING_START = f"{DOMAIN}_preconditioning_start"
EVENT_PRECONDITIONING_COMPLETE = f"{DOMAIN}_preconditioning_complete"
EVENT_OCCUPANCY_FORECAST_CHANGED = f"{DOMAIN}_occupancy_forecast_changed"
EVENT_CALENDAR_OVERRIDE = f"{DOMAIN}_calendar_override"

# Pre-conditioning phase
PHASE_PRECONDITIONING = "pre-conditioning"

# Room-aware occupancy-weighted indoor sensing (all optional)
CONF_INDOOR_WEIGHTING_MODE = "indoor_weighting_mode"
CONF_AREA_SENSOR_CONFIG = "area_sensor_config"
CONF_ROOM_OCCUPANCY_DEBOUNCE_MINUTES = "room_occupancy_debounce_minutes"
CONF_OCCUPIED_WEIGHT_MULTIPLIER = "occupied_weight_multiplier"

WEIGHTING_MODE_EQUAL = "equal"
WEIGHTING_MODE_OCCUPIED_ONLY = "occupied_only"
WEIGHTING_MODE_WEIGHTED = "weighted"

DEFAULT_INDOOR_WEIGHTING_MODE = WEIGHTING_MODE_EQUAL
DEFAULT_ROOM_OCCUPANCY_DEBOUNCE_MINUTES = 10
DEFAULT_OCCUPIED_WEIGHT_MULTIPLIER = 3.0
DEFAULT_SPIKE_HUMIDITY_THRESHOLD = 15.0  # % RH jump in 10 min
DEFAULT_SPIKE_TEMP_THRESHOLD = 5.0  # °F jump in 10 min
DEFAULT_SPIKE_WINDOW_MINUTES = 10
DEFAULT_SPIKE_HISTORY_MINUTES = 30

# History bootstrap
CONF_HISTORY_BOOTSTRAP_DAYS = "history_bootstrap_days"
DEFAULT_HISTORY_BOOTSTRAP_DAYS = 10
MAX_BOOTSTRAP_RETRIES = 3
BOOTSTRAP_RETRY_DELAY_SECONDS = 86400  # 24 hours

# EMA temperature smoothing
DEFAULT_EMA_ALPHA = 0.2  # weight for new reading (lower = more smoothing)

# Door/window debounce
DEFAULT_DOOR_WINDOW_DEBOUNCE_SECONDS = 120  # 2 minutes

# Thermostat satellite sensor blend mitigation
CONF_BLEND_MITIGATION_MODE = "blend_mitigation_mode"
CONF_THERMOSTAT_OCCUPANCY_ENTITY = "thermostat_occupancy_entity"
CONF_BLEND_SCHEDULE_START = "blend_schedule_start"
CONF_BLEND_SCHEDULE_END = "blend_schedule_end"
CONF_BLEND_OUTLIER_THRESHOLD_F = "blend_outlier_threshold_f"

BLEND_MODE_NONE = "none"
BLEND_MODE_OCCUPANCY = "occupancy"
BLEND_MODE_SCHEDULE = "schedule"
BLEND_MODE_MEDIAN = "median"

DEFAULT_BLEND_OUTLIER_THRESHOLD_F = 3.0  # °F from median to count as outlier
DEFAULT_BLEND_SCHEDULE_START = "22:00"  # start of nightly suppression window
DEFAULT_BLEND_SCHEDULE_END = "08:00"  # end of nightly suppression window

# Sleep schedule (optional — tighter comfort bounds during sleeping hours)
CONF_SLEEP_SCHEDULE_ENABLED = "sleep_schedule_enabled"
CONF_SLEEP_SCHEDULE_START = "sleep_schedule_start"
CONF_SLEEP_SCHEDULE_END = "sleep_schedule_end"
CONF_SLEEP_COMFORT_COOL_MIN = "sleep_comfort_cool_min"
CONF_SLEEP_COMFORT_COOL_MAX = "sleep_comfort_cool_max"
CONF_SLEEP_COMFORT_HEAT_MIN = "sleep_comfort_heat_min"
CONF_SLEEP_COMFORT_HEAT_MAX = "sleep_comfort_heat_max"

DEFAULT_SLEEP_SCHEDULE_ENABLED = False
DEFAULT_SLEEP_SCHEDULE_START = "22:00"
DEFAULT_SLEEP_SCHEDULE_END = "07:00"
DEFAULT_SLEEP_COMFORT_COOL_MIN = 70.0
DEFAULT_SLEEP_COMFORT_COOL_MAX = 76.0
DEFAULT_SLEEP_COMFORT_HEAT_MIN = 60.0
DEFAULT_SLEEP_COMFORT_HEAT_MAX = 66.0

# Morning recovery: how the heat floor returns from the sleep floor to the
# daytime floor. See engine/morning_recovery.py.
CONF_MORNING_RECOVERY_MODE = "morning_recovery_mode"
CONF_MORNING_WEEKDAY_TIME = "morning_weekday_time"
CONF_MORNING_WEEKEND_TIME = "morning_weekend_time"
CONF_MORNING_HOLD_TEMP = "morning_hold_temp"
CONF_MORNING_WARM_OUTDOOR_TEMP = "morning_warm_outdoor_temp"

MORNING_RECOVERY_WARM_BY = "warm_by"
MORNING_RECOVERY_WAIT_FOR_WARMTH = "wait_for_warmth"
MORNING_RECOVERY_AT_SLEEP_END = "sleep_end"

DEFAULT_MORNING_RECOVERY_MODE = MORNING_RECOVERY_WARM_BY
DEFAULT_MORNING_WEEKDAY_TIME = "09:00"
DEFAULT_MORNING_WEEKEND_TIME = "09:00"
DEFAULT_MORNING_WARM_OUTDOOR_TEMP = 35.0

# Humidity-gated sensor squelching (wet room exclusion)
CONF_HUMIDITY_SQUELCH_PAIRS = "humidity_squelch_pairs"
DEFAULT_HUMIDITY_SQUELCH_ON = 65.0  # %RH — activate squelch above this
DEFAULT_HUMIDITY_SQUELCH_OFF = 55.0  # %RH — deactivate squelch below this

# Setpoint switching penalty
DEFAULT_SWITCHING_PENALTY_WEIGHT = 0.3  # soft penalty for consecutive setpoint changes

# Zone-aware presence (extends existing presence detection)
CONF_HOME_ZONE_STATES = "home_zone_states"  # extra person states that count as home
DEFAULT_HOME_ZONE_STATES: list[str] = []  # empty = only "home"/"on" count

# Thermostat profile control (optional — controls home/away/sleep comfort profile)
CONF_PROFILE_CONTROL_ENABLED = "profile_control_enabled"
CONF_PROFILE_ENTITY = "profile_entity"  # select.* entity ID
CONF_PROFILE_ENTITY_TYPE = "profile_entity_type"  # "select" or "preset"
CONF_PROFILE_MAP_HOME = "profile_map_home"
CONF_PROFILE_MAP_AWAY = "profile_map_away"
CONF_PROFILE_MAP_SLEEP = "profile_map_sleep"
CONF_ARRIVAL_SLEEP_CUTOFF = "arrival_sleep_cutoff"
CONF_SLEEP_AWAY_OVERRIDE = "sleep_away_override"
CONF_SLEEP_AWAY_DELAY_MINUTES = "sleep_away_delay_minutes"

PROFILE_TYPE_SELECT = "select"
PROFILE_TYPE_PRESET = "preset"

DEFAULT_PROFILE_CONTROL_ENABLED = False
DEFAULT_PROFILE_ENTITY_TYPE = PROFILE_TYPE_SELECT
DEFAULT_PROFILE_MAP_HOME = "home"
DEFAULT_PROFILE_MAP_AWAY = "away"
DEFAULT_PROFILE_MAP_SLEEP = "sleep"
DEFAULT_ARRIVAL_SLEEP_CUTOFF = "21:30"
DEFAULT_SLEEP_AWAY_OVERRIDE = True
DEFAULT_SLEEP_AWAY_DELAY_MINUTES = 10

EVENT_PROFILE_CHANGED = f"{DOMAIN}_profile_changed"

# Resilience constants
CONF_WEATHER_ENTITIES = "weather_entities"
DEFAULT_FORECAST_CACHE_MAX_AGE_HOURS = 3
DEFAULT_THERMOSTAT_TOLERANCE_CYCLES = 3  # 15 min at 5-min intervals
