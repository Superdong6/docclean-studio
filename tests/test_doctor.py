from __future__ import annotations

from docclean.doctor import check_deepseek, check_math_preview


def test_doctor_math_preview_renders_png():
    item = check_math_preview()
    assert item["ok"] is True
    assert "mathtext" in item["detail"]


def test_doctor_deepseek_summary_never_echoes_key(monkeypatch):
    from docclean.ai import client as client_module

    fake_key = "sk-doctor-regression-not-a-real-key"

    class FakeStore:
        def get(self):
            return fake_key

    monkeypatch.setattr(client_module, "CredentialStore", FakeStore)
    item = check_deepseek({})
    assert item["ok"] is True
    assert fake_key not in str(item)