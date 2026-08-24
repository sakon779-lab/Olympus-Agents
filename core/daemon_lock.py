# -*- coding: utf-8 -*-
"""Singleton pid-lock สำหรับ host daemon (merge watcher / kb sync) — SCRUM-63 follow-up

ทำไมต้องมี: daemon พวกนี้เปิดได้จากสองทาง (มือ + ปุ่มบน monitor ผ่าน run_engine) — สองตัวซ้อน
ไม่ใช่แค่เปลือง: merge watcher สองตัวอ่าน/เขียน state file แข่งกัน อาจ deploy การ์ดเดียวซ้ำสองรอบ.
lock = ไฟล์ logs/<name>.pid ถือ pid ของตัวที่รันอยู่; pid ตายแล้ว = lock stale เข้าแทนได้เลย
(daemon โดน kill -9 ไม่มีจังหวะ release — ห้ามให้ lock ค้างขวางการ start รอบหน้า)
"""
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LOCK_DIR = os.path.join(_ROOT, "logs")


def _path(name: str) -> str:
    return os.path.join(_LOCK_DIR, f"{name}.pid")


def holder(name: str):
    """pid ของตัวที่ถือ lock และยังมีชีวิต — stale lock ถูกเก็บกวาดทิ้งเงียบๆ"""
    try:
        with open(_path(name), encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return None
    try:
        import psutil
        if psutil.pid_exists(pid):
            return pid
    except Exception:
        return pid  # อ่านสถานะ process ไม่ได้ → ถือว่ายังอยู่ (ห้าม start ซ้อนเพราะเดา)
    try:
        os.remove(_path(name))
    except OSError:
        pass
    return None


def acquire(name: str) -> bool:
    """จอง lock ให้ process ปัจจุบัน — False เมื่อมีตัวอื่นถืออยู่จริง"""
    if holder(name) is not None:
        return False
    os.makedirs(_LOCK_DIR, exist_ok=True)
    with open(_path(name), "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))
    return True


def release(name: str):
    """คืน lock — เฉพาะเมื่อเราเป็นคนถือ (อย่าลบของ process อื่น)"""
    try:
        # อ่านให้จบ-ปิดไฟล์ก่อนค่อยลบ: Windows ไม่ยอมลบไฟล์ที่ยังเปิดอยู่ (WinError 32)
        # และ PermissionError เป็น OSError ที่ except ข้างล่างกลืนเงียบ — eval จับได้
        with open(_path(name), encoding="utf-8") as f:
            mine = int(f.read().strip()) == os.getpid()
        if mine:
            os.remove(_path(name))
    except (OSError, ValueError):
        pass
