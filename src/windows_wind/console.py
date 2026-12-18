"""Everything that prints to, or asks the user through, the Dynamic Island or voice."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field


def say(text: str) -> None:
    try:
        print(text, flush=True)
    except OSError:
        pass


@dataclass
class ApprovalState:
    """Non-blocking approval state resolved via Dynamic Island buttons or spoken yes/no."""

    what: str = ""
    _fut: asyncio.Future[bool] | None = field(default=None, repr=False)
    _loop: asyncio.AbstractEventLoop | None = field(default=None, repr=False)

    @property
    def is_pending(self) -> bool:
        return self._fut is not None and not self._fut.done()

    def begin(self, what: str) -> asyncio.Future[bool]:
        loop = asyncio.get_running_loop()
        if self._fut is not None and not self._fut.done():
            self._fut.cancel()
        fut: asyncio.Future[bool] = loop.create_future()
        self.what = what
        self._fut = fut
        self._loop = loop
        return fut

    def resolve(self, approved: bool) -> bool:
        """Resolve any pending approval from any thread. Returns True if a pending approval was resolved."""
        fut = self._fut
        loop = self._loop
        if fut is None or fut.done() or loop is None:
            return False

        def _set() -> None:
            if not fut.done():
                fut.set_result(bool(approved))

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            _set()
        else:
            loop.call_soon_threadsafe(_set)
        return True

    def clear(self) -> None:
        self.what = ""
        self._fut = None
        self._loop = None


async def ask_console(what: str) -> bool:
    """Legacy console helper retained for compatibility; non-blocking voice/UI approval is preferred."""
    say(f"  [approval needed] {what} — say 'yes' to allow or 'no' to cancel.")
    return False


def make_confirmer(island, approval: ApprovalState | None = None, timeout: float = 30.0):
    """Return a non-blocking async confirmer using Dynamic Island buttons and voice yes/no."""
    state = approval if approval is not None else ApprovalState()

    async def confirm(what: str) -> bool:
        say(f"  [confirm] Allow: {what}? (click Allow/Deny on Dynamic Island, or say 'yes'/'no')")
        voice_fut = state.begin(what)
        island_task = asyncio.create_task(island.confirm(what, timeout=timeout))
        try:
            done, pending = await asyncio.wait(
                {island_task, voice_fut},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                say(f"  [confirm] {what}: timed out (denied)")
                return False
            first = next(iter(done))
            if first is island_task:
                res = first.result()
                if res is None:
                    # No Dynamic Island UI active: wait cleanly for spoken yes/no until timeout.
                    try:
                        vres = await asyncio.wait_for(voice_fut, timeout=timeout)
                    except asyncio.TimeoutError:
                        say(f"  [confirm] {what}: timed out (denied)")
                        return False
                    say(f"  [voice] {what}: {'allowed' if vres else 'denied'}")
                    return bool(vres)
                say(f"  [island] {what}: {'allowed' if res else 'denied'}")
                return bool(res)
            vres = first.result()
            say(f"  [voice] {what}: {'allowed' if vres else 'denied'}")
            return bool(vres)
        finally:
            state.clear()
            if not island_task.done():
                island_task.cancel()
                try:
                    await island_task
                except BaseException:
                    pass
            if not voice_fut.done():
                voice_fut.cancel()

    return confirm
