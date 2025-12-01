# modbus_poller.py
import asyncio
from dataclasses import dataclass
from contextlib import suppress

from pymodbus.client import AsyncModbusTcpClient


@dataclass(frozen=True)
class ModbusPollerConfig:
    host: str
    port: int = 502
    device_id: int = 1
    voltage_reg: int = 0        # usually 0-based offset
    current_reg: int = 1
    poll_seconds: float = 1.0
    connect_retry_seconds: float = 1.0


class ModbusPoller:
    """
    One poller task that serializes Modbus reads.
    (PyModbus client usage is typically not thread-safe, so keep this single-task.)
    """
    def __init__(self, cfg: ModbusPollerConfig, state):
        self.cfg = cfg
        self.state = state
        self._task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()

    async def start(self):
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run())

    async def stop(self):
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task

    async def _run(self):
        client = AsyncModbusTcpClient(self.cfg.host, port=self.cfg.port)
        try:
            while not self._stop_event.is_set():
                try:
                    if not client.connected:
                        await client.connect()
                        if not client.connected:
                            self.state.meter_comm_ok = False
                            await asyncio.sleep(self.cfg.connect_retry_seconds)
                            continue

                    rr = await client.read_holding_registers(
                        self.cfg.voltage_reg,
                        count=2,
                        device_id=self.cfg.device_id
                    )

                    if rr.isError():
                        self.state.meter_comm_ok = False
                    else:
                        self.state.Voltage = int(rr.registers[0])
                        self.state.Current = int(rr.registers[1])
                        self.state.meter_comm_ok = True

                except Exception:
                    self.state.meter_comm_ok = False

                await asyncio.sleep(self.cfg.poll_seconds)

        finally:
            # close socket
            with suppress(Exception):
                await client.close()
