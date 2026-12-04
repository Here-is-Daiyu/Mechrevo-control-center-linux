"""Named open-revo MUX sequence; hardware transport stays in the existing owner.

The installed next-boot helper and named validation runner share this sequence.
The older apply-mux entry is separate and remains frozen.
"""

UPSTREAM_COMMIT = "34b10d01c8666de374af2fad15b6810847584d77"
ACKNOWLEDGEMENTS = {
    "hybrid": "I_ACCEPT_ONE_OPEN_REVO_MUX_DGPU_TO_HYBRID_TEST",
    "dgpu": "I_ACCEPT_ONE_OPEN_REVO_MUX_HYBRID_TO_DGPU_TEST",
}


def mux_switch_plan(target: str) -> list[tuple[str, float | None]]:
    if target not in ACKNOWLEDGEMENTS:
        raise ValueError("only Hybrid/dGPU MUX transitions are supported")
    steps = [("freeze-and-quiesce", None)]
    if target == "hybrid":
        steps += [("prewrite-selector-off", None), ("prewrite-pci-rescan", None), ("prewrite-settle", 0.3)]
    return steps + [
        ("unlock-oem-magic-door", None), ("write-oem-display-mode", None), ("nvram-settle", 0.8),
        ("postwrite-selector-off", None), ("verify-exact-efi-image", None),
        ("prereboot-selector-off", None), ("prereboot-pipeline-rescan", None), ("prereboot-pipeline-settle", 0.3),
        ("prereboot-selector-sync-off", None), ("stop-nvidia-services", None),
        ("prereboot-pci-rescan", None), ("prereboot-stabilize", 1.8), ("save-pre-reboot", None),
    ]


def run_mux_switch(target: str, perform) -> None:
    """Stop at the first failure. Never retry a selector, EFI write, or reboot.

    The ordinary Linux reboot is deliberately a separate, explicit runner flag.
    Upstream's ignored errors and Windows /f fallback are not carried over.
    """
    for name, delay in mux_switch_plan(target):
        perform(name, delay)
