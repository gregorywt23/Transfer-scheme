from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from enum import Enum
import random
from contextlib import asynccontextmanager

from modbus_poller import ModbusPoller, ModbusPollerConfig
from Logger import DBConfig, init_db, insert_event, insert_meter_sample, get_recent_events, get_events_after_id

db_cfg = DBConfig(path="sim.db")

# state = SystemState()

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1) init DB
    init_db(db_cfg)
    insert_event(db_cfg, "BOOT", {"msg": "app started"})

    # 2) start modbus poller
    cfg = ModbusPollerConfig(
        host="192.168.127.136",
        port=5020,
        device_id=1,
        voltage_reg=1,
        current_reg=2,
        poll_seconds=1.0,
    )
    poller = ModbusPoller(cfg, state)
    await poller.start()

    # app runs here
    yield

    # shutdown
    await poller.stop()
    insert_event(db_cfg, "SHUTDOWN", {"msg": "app stopped"})

app = FastAPI(title="Load Transfer Scheme Simulator", lifespan=lifespan)

app.mount("/static", StaticFiles(directory="static"), name="static")
app.mount("/images", StaticFiles(directory="static/images"), name="images")

class PQMeterState(str, Enum):
    Unstable = "Transfer"
    Stable = "Good"
    
class SourceStatus(str, Enum):
    OK = "OK"
    FAILED = "FAILED"
    OFF = "OFF"  # for generator not running

class BreakerState(str, Enum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"

class Mode(str, Enum):
    AUTO = "AUTO"
    MANUAL = "MANUAL"


class SystemState(BaseModel):
    mode: Mode = Mode.AUTO
    PQstateG: PQMeterState = PQMeterState.Stable
    PQstateB: PQMeterState = PQMeterState.Stable
    pq_bad: bool = False
    Voltage: int = 480
    Current: int = 200
    s1_status: SourceStatus = SourceStatus.OK
    s2_status: SourceStatus = SourceStatus.OFF
    cb1: BreakerState = BreakerState.CLOSED  # Utility feeding load
    cb2: BreakerState = BreakerState.OPEN
    generator_running: bool = False
    meter_comm_ok: bool = False
    alarm_active: bool = False
    alarm_text: str = ""
    
state = SystemState()

def clamp_sources():
    # If utility is failed, it cannot feed
    if state.s1_status == SourceStatus.FAILED:
        state.cb1 = BreakerState.OPEN

    # If generator source is failed, it cannot feed
    if state.s2_status == SourceStatus.FAILED:
        state.cb2 = BreakerState.OPEN
        state.generator_running = False

    enforce_interlock()

def enforce_interlock():
    # If both breakers are somehow closed, open CB2 (generator side)
    if state.cb1 == BreakerState.CLOSED and state.cb2 == BreakerState.CLOSED:
        state.cb2 = BreakerState.OPEN

def Transfer_to_gen(reason: str = "UNKNOWN"):
    # If generator source is failed, block transfer + alarm
    if state.s2_status == SourceStatus.FAILED:
        state.cb1 = BreakerState.OPEN
        state.cb2 = BreakerState.OPEN
        state.generator_running = False
        enforce_interlock()

        state.alarm_active = True
        state.alarm_text = f"TRANSFER BLOCKED ({reason}): S2 FAILED"
        insert_event(db_cfg, "TRANSFER_BLOCKED", {"reason": reason})
        return

    # Transfer allowed
    state.cb1 = BreakerState.OPEN
    state.cb2 = BreakerState.CLOSED
    state.generator_running = True
    state.s2_status = SourceStatus.OK
    enforce_interlock()

    state.alarm_active = False
    state.alarm_text = ""
    insert_event(db_cfg, "TRANSFER_TO_GEN", {"reason": reason})

def auto_logic():
    """Simple automatic transfer logic."""
    if state.mode != Mode.AUTO:
        return

    # Normal: Utility healthy → CB1 closed, CB2 open, generator off
    if state.s1_status == SourceStatus.FAILED:
        Transfer_to_gen("S1_FAILED")
        return

    #Powerqualityissues
    if state.PQstateB == PQMeterState.Unstable or state.pq_bad:
        Transfer_to_gen("PQ_BAD")
        return
    
    # Utility failed
    state.cb1 = BreakerState.CLOSED
    state.cb2 = BreakerState.OPEN
    state.generator_running = False
    state.s2_status = SourceStatus.OK
    state.alarm_active = False
    state.alarm_text = ""
    enforce_interlock()

def randomize_meter():
    # baseline ranges
    if state.pq_bad:
        v_base = random.randint(430, 470)     # saggy-ish
        i_base = random.randint(600, 1100)    # heavier load
        spike_chance = 0.12                   # 12% chance per /state poll
    else:
        v_base = random.randint(475, 485)
        i_base = random.randint(100, 600)
        spike_chance = 0.03

    V = v_base
    I = i_base
    
    r = random.random()
    if r < spike_chance:
        event = random.choice(["v_sag", "v_swell", "i_spike"])
        if event == "v_sag":
            V = max(0, V - random.randint(30, 80))
        elif event == "v_swell":
            V = V + random.randint(20, 60)
        elif event == "i_spike":
            I = I + random.randint(500, 1500)

    state.Voltage = V
    state.Current = I
    
from Logger import insert_meter_sample
@app.get("/state", response_model=SystemState)
def get_state():
    if not state.meter_comm_ok:
        randomize_meter()
    clamp_sources()
    auto_logic()
    clamp_sources()
    insert_meter_sample(db_cfg, state)
    return state


class ModeChange(BaseModel):
    mode: Mode


@app.post("/mode")
def set_mode(req: ModeChange):
    state.mode = req.mode
    auto_logic()
    return state

@app.post("/PQBad")
def pq_bad():
    state.pq_bad = True
    state.PQstateB = PQMeterState.Unstable
    auto_logic()
    insert_event(db_cfg, "PQ_BAD", {"PowerQualityAlert": str("Power Quality Exceeded limits")})
    return state

@app.post("/PQGood")
def pq_good():
    state.pq_bad = False
    state.PQstateB = PQMeterState.Stable
    state.PQstateG = PQMeterState.Stable
    auto_logic()
    insert_event(db_cfg, "PQ_Good", {"PowerQualityAlert": str("Power Quality Returned to Normal limits")})
    return state

@app.post("/fail_s1")
def fail_s1():
    state.s1_status = SourceStatus.FAILED
    clamp_sources()
    auto_logic()
    clamp_sources()
    insert_event(db_cfg, "Source 1 State Change", {"Source1": str("Source 1 Unavailable")})
    return state


@app.post("/restore_s1")
def restore_s1():
    state.s1_status = SourceStatus.OK
    clamp_sources()
    auto_logic()
    clamp_sources()
    insert_event(db_cfg, "Source 1 State Change", {"Source1": str("Source 1 Available")})
    return state

@app.post("/fail_s2")
def fail_s2():
    state.s2_status = SourceStatus.FAILED
    state.generator_running = False
    state.cb2 = BreakerState.OPEN
    enforce_interlock()
    insert_event(db_cfg, "S2_FAILED", {"Source2": str("Generator unavailable")})
    return state

@app.post("/restore_s2")
def restore_s2():
    state.s2_status = SourceStatus.OK   # ✅ available
    state.generator_running = False
    state.cb2 = BreakerState.OPEN
    state.alarm_active = False
    state.alarm_text = ""
    insert_event(db_cfg, "S2_RESTORED", {"Source2": "Generator available (stopped)"})
    return state


@app.post("/manual/cb1/{new_state}")
def set_cb1(new_state: BreakerState):
    if state.mode != Mode.MANUAL:
        insert_event(db_cfg, "CMD_BLOCKED", {"cmd": "CB1", "reason": "NOT IN MANUAL"})
        return state

    if new_state == BreakerState.CLOSED and state.s1_status == SourceStatus.FAILED:
        insert_event(db_cfg, "CMD_BLOCKED", {"cmd": "CB1_CLOSE", "reason": "S1 FAILED"})
        state.cb1 = BreakerState.OPEN
        clamp_sources()
        return state

    state.cb1 = new_state
    clamp_sources()
    insert_event(db_cfg, "CB1_CMD", {"state": state.cb1})
    return state

@app.get("/events")
def events(after_id: int = 0, limit: int = 200):
    return get_events_after_id(db_cfg, after_id=after_id, limit=limit)

@app.post("/gen/start")
def gen_start():
    if state.mode != Mode.MANUAL:
        insert_event(db_cfg, "CMD_BLOCKED", {"cmd": "GEN_START", "reason": "NOT IN MANUAL"})
        return state

    if state.s2_status == SourceStatus.FAILED:
        insert_event(db_cfg, "GEN_START_BLOCKED", {"reason": "S2 FAILED"})
        return state

    state.generator_running = True
    state.s2_status = SourceStatus.OK
    insert_event(db_cfg, "GEN_START", {"msg": "Generator started"})
    clamp_sources()
    return state

@app.post("/gen/stop")
def gen_stop():
    if state.mode != Mode.MANUAL:
        insert_event(db_cfg, "CMD_BLOCKED", {"cmd": "GEN_STOP", "reason": "NOT IN MANUAL"})
        return state

    state.generator_running = False
    # keep S2 "available but stopped"
    state.s2_status = SourceStatus.OK
    insert_event(db_cfg, "GEN_STOP", {"msg": "Generator stopped"})
    clamp_sources()
    return state



@app.post("/manual/cb2/{new_state}")
def set_cb2(new_state: BreakerState):
    if state.mode != Mode.MANUAL:
        insert_event(db_cfg, "CMD_BLOCKED", {"cmd": "CB2", "reason": "NOT IN MANUAL"})
        return state

    if new_state == BreakerState.CLOSED and state.s2_status == SourceStatus.FAILED:
        insert_event(db_cfg, "CMD_BLOCKED", {"cmd": "CB2_CLOSE", "reason": "S2 FAILED"})
        state.cb2 = BreakerState.OPEN
        clamp_sources()
        return state

    # Optional realism: must be running to close CB2
    if new_state == BreakerState.CLOSED and not state.generator_running:
        insert_event(db_cfg, "CMD_BLOCKED", {"cmd": "CB2_CLOSE", "reason": "GEN NOT RUNNING"})
        state.cb2 = BreakerState.OPEN
        clamp_sources()
        return state

    state.cb2 = new_state
    clamp_sources()
    insert_event(db_cfg, "CB2_CMD", {"state": state.cb2})
    return state