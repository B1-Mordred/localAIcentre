"""Physical scheduling domains. The hub, not a client-supplied owner ID, selects the GPU."""
from __future__ import annotations

B1 = "b1-gpu"
P40 = "p40-gpu"
GROUPS = (B1, P40)
LOCAL_RUNTIMES = ("localai", "comfyui", "voicebox", "lipsync", "strata", "bienenelfe")
PRIVATE_CHAT_RUNTIMES = frozenset({"strata", "bienenelfe"})
REMOTE_RUNTIMES = (
    "lan-localai-worker", "lan-deepseek-worker", "lan-qwen-worker",
    "lan-p40-media", "lan-p40-wangp", "lan-pinokio-worker", "lan-facefusion-worker",
)
DEVICE_GROUP_BY_RUNTIME = {
    **dict.fromkeys(LOCAL_RUNTIMES, B1),
    **dict.fromkeys(REMOTE_RUNTIMES, P40),
}
# Keep the deployed B1 key (and its fencing epoch) across upgrades.
LEASE_IDS = {B1: "gpu", P40: "p40-gpu"}


def for_group(group: str) -> list[str]:
    return list({B1: LOCAL_RUNTIMES, P40: REMOTE_RUNTIMES}[group])


def peers(runtime: str) -> list[str]:
    return for_group(DEVICE_GROUP_BY_RUNTIME[runtime])


class ReservationConflict(Exception):
    def __init__(self, active: dict):
        super().__init__("device already reserved")
        self.active = active


class LeaseOwner(str):
    """An opaque, in-process owner bound to a device through stream/cleanup callbacks.

    Only the original string goes on the wire and into audit/lease rows. Rebuild
    the binding from the trusted runtime on every new request (including renewals).
    """
    device_group: str

    def __new__(cls, owner: str, device_group: str):
        if device_group not in GROUPS:
            raise ValueError("unknown scheduler device")
        instance = super().__new__(cls, owner)
        instance.device_group = device_group
        return instance

    def __getnewargs__(self):
        return str(self), self.device_group

    @classmethod
    def for_runtime(cls, owner: str, runtime: str) -> LeaseOwner:
        return cls(owner, DEVICE_GROUP_BY_RUNTIME[runtime])


def group_of(owner: str) -> str:
    # Plain legacy leases (ComfyUI native and local administrative calls) are B1.
    return owner.device_group if isinstance(owner, LeaseOwner) else B1
