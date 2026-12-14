"""WordAssembler — потоковый жадный матчер дисков под слоты слова.

Конвейер-сортировщик: диски едут по одному, нейросеть распознаёт букву+угол. Каждый
диск предлагается матчеру (``offer``); он кладётся в ПЕРВЫЙ незаполненный слот с этой
буквой и возвращает задание роботу {x_mm, y_mm, angle_deg}. Ненужные буквы и дубли
(когда все такие слоты уже заполнены) отклоняются (``None``). Слово готово (``done``),
когда заполнены все слоты.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

from . import geometry
from .geometry import Point


@dataclass
class Slot:
    """Один слот слова: целевая буква и координата центра диска на столе (мм)."""

    char: str
    x_mm: float
    y_mm: float
    state: str = "."
    job_id: str = ""
    returning: bool = False
    last_job_id: str = ""

    @property
    def filled(self) -> bool:
        return self.state == "#"


class WordAssembler:
    """Состояние раскладки одного слова (какие слоты уже заполнены)."""

    def __init__(self, slots: list[Slot]) -> None:
        self._slots: list[Slot] = list(slots)
        self._owner = uuid4().hex
        self._counter = 0

    @classmethod
    def from_word(
        cls,
        text: str,
        first: Point,
        last: Point,
        gap_slots: int = 1,
    ) -> WordAssembler:
        """Собрать матчер из слова и координат первого/последнего диска."""
        cells = geometry.parse_word(text, gap_slots)
        letters = [c for c in cells if c is not None]
        positions = geometry.slot_positions(first, last, cells)
        slots = [Slot(ch, x, y) for ch, (x, y) in zip(letters, positions)]
        return cls(slots)

    # --- состояние ---

    @property
    def slots(self) -> list[Slot]:
        """Слоты слова (для отрисовки/прогресса)."""
        return self._slots

    @property
    def total(self) -> int:
        """Сколько всего слотов (букв)."""
        return len(self._slots)

    @property
    def filled_count(self) -> int:
        """Сколько слотов заполнено."""
        return sum(1 for s in self._slots if s.filled)

    @property
    def remaining(self) -> int:
        """Сколько слотов осталось заполнить."""
        return self.total - self.filled_count

    @property
    def done(self) -> bool:
        """Все слоты заполнены (и слово непустое)."""
        return bool(self._slots) and all(s.filled and not s.job_id for s in self._slots)

    @property
    def next_letter(self) -> str:
        """Первая ещё не заполненная буква (или '')."""
        for s in self._slots:
            if s.state == ".":
                return s.char
        return ""

    @property
    def busy(self) -> bool:
        return any(s.job_id or s.state == "!" for s in self._slots)

    def reset(self) -> bool:
        if self.busy:
            return False
        for s in self._slots:
            s.state = "."
            s.last_job_id = ""
        return True

    def begin_return(self, idx: int, key: str) -> None:
        slot = self._slots[idx]
        if not key or not slot.filled or slot.job_id or any(s.job_id == key for s in self._slots):
            raise ValueError("нет подтверждённой укладки для возврата")
        slot.job_id = key
        slot.returning = True

    def finish(self, key: str, stage: str) -> bool:
        """Закрыть только собственный резерв. Неопределённость снимается отдельной сверкой."""
        if not key or stage not in ("done", "refused", "dropped", "cancelled", "unknown"):
            return False
        slot = next((s for s in self._slots if s.job_id == key), None)
        if slot is None or slot.state == "!":
            return False
        if stage == "unknown":
            slot.state = "!"
        else:
            slot.state = "#" if (stage == "done") != slot.returning else "."
            slot.last_job_id = key
            slot.job_id = ""
            slot.returning = False
        return True

    def dispute(self, key: str) -> None:
        """Позднее противоречие не меняет резерв уже другой попытки."""
        for slot in self._slots:
            if slot.last_job_id == key and not slot.job_id:
                slot.state = "!"
                slot.job_id = key
                return

    def slots_of(self, label: str) -> list[int]:
        """Индексы ячеек с буквой ``label`` по возрастанию, независимо от заполнения (``[]`` — буквы нет)."""
        norm = (label or "").strip().upper()
        return [idx for idx, s in enumerate(self._slots) if s.char == norm]

    # --- матчинг ---

    def offer(
        self,
        label: str,
        angle_deg: float,
        angle_valid: bool,
        *,
        job_id: str | None = None,
        zero_deg: float = 0.0,
        sign: float = 1.0,
    ) -> dict | None:
        """Предложить распознанный диск. Вернёт задание роботу или None (не нужен).

        Жадно: первый незаполненный слот с буквой ``label``. ``zero_deg``/``sign`` —
        калибровка угла (см. geometry.correction_angle).
        """
        norm = (label or "").strip().upper()
        if not norm:
            return None
        for idx, s in enumerate(self._slots):
            if s.state == "." and s.char == norm:
                corr = geometry.correction_angle(angle_deg, angle_valid, zero_deg, sign)
                if job_id is None:
                    self._counter += 1
                    job_id = f"{self._owner}-{self._counter}"
                if not job_id or any(slot.job_id == job_id for slot in self._slots):
                    raise ValueError("повтор ключа задания")
                s.state = "r"
                s.job_id = job_id
                return {
                    "job_id": job_id,
                    "slot": idx,
                    "char": norm,
                    "x_mm": s.x_mm,
                    "y_mm": s.y_mm,
                    "angle_deg": corr,
                    "raw_angle_deg": float(angle_deg),
                }
        return None
