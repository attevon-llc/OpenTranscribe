"""TORCH_DEVICE=cuda on a PyTorch that cannot use CUDA falls back instead of crashing.

The installer writes TORCH_DEVICE=cuda on any host with a GPU, the lite image's PyTorch is a
CPU-only build, and binding a device there raised ``AttributeError: module 'torch._C' has no
attribute '_cuda_setDevice'``: every upload on a lite install on a GPU host ended in error
(found by the v0.7.0 release rehearsal, lite scenario).
"""

from __future__ import annotations

import logging

import pytest

from app.utils.hardware_detection import HardwareConfig


@pytest.fixture
def cpu_only_torch(monkeypatch: pytest.MonkeyPatch) -> None:
    import torch

    def no_cuda(*_args: object, **_kwargs: object) -> None:
        raise AttributeError("module 'torch._C' has no attribute '_cuda_setDevice'")

    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(torch.cuda, "set_device", no_cuda)
    monkeypatch.setattr(torch.version, "cuda", None)


def test_forced_cuda_on_a_cpu_only_torch_uses_the_cpu(
    cpu_only_torch: None, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="app.utils.hardware_detection"):
        config = HardwareConfig(force_device="cuda")

    assert config.device == "cpu"
    assert config.compute_type == "int8"
    assert any("a CPU-only build" in r.getMessage() for r in caplog.records)


def test_a_forced_cpu_is_left_alone(cpu_only_torch: None) -> None:
    assert HardwareConfig(force_device="cpu").device == "cpu"
