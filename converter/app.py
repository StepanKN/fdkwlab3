"""Графический интерфейс конвертера валют на Tkinter."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from converter.cache import RateCache
from converter.conversion import (
    ValidationError,
    convert_amount,
    format_converted_amount,
)
from converter.rates import (
    NoPublicationsInRangeError,
    RateSnapshot,
    RatesError,
    RatesLoadResult,
    load_latest_rates,
)

RatesLoader = Callable[[], RatesLoadResult]


class CurrencyConverterApp:
    """Окно конвертера валют с фоновой загрузкой курсов и поддержкой кэша."""

    def __init__(
        self,
        root: tk.Tk,
        *,
        cache: RateCache | None = None,
        loader: RatesLoader = load_latest_rates,
        ask_cache_consent: Callable[[str, str], bool] | None = None,
        auto_load: bool = True,
    ) -> None:
        self.root = root
        self._cache = cache if cache is not None else RateCache()
        self._loader = loader
        self._ask_cache_consent = (
            ask_cache_consent
            if ask_cache_consent is not None
            else lambda title, message: messagebox.askyesno(title, message, parent=self.root)
        )

        self._queue: queue.Queue[tuple[int, str, object]] = queue.Queue()
        self._request_seq = 0
        self._active_snapshot: RateSnapshot | None = None
        self._is_previous_publication = False
        self._is_cached_snapshot = False
        self._is_loading = False
        self._poll_after_id: str | None = None

        self.root.title("Конвертер валют — НБМ")
        self.root.minsize(540, 400)

        self.status_var = tk.StringVar(value="Инициализация...")
        self.amount_var = tk.StringVar()
        self.from_var = tk.StringVar()
        self.to_var = tk.StringVar()
        self.hint_var = tk.StringVar(
            value="Подсказка: введите положительное число (точка или запятая)."
        )
        self.error_var = tk.StringVar()
        self.result_var = tk.StringVar()
        self.result_meta_var = tk.StringVar()

        self._build_ui()
        self._bind_events()
        self._update_controls_state()

        if auto_load:
            self.start_loading()

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=16)
        main.pack(fill="both", expand=True)

        header = ttk.Frame(main)
        header.pack(fill="x", pady=(0, 12))

        title_label = ttk.Label(
            header,
            text="Конвертер валют (Национальный банк Молдовы)",
            font=("Segoe UI", 12, "bold"),
        )
        title_label.pack(side="left", anchor="w")

        self.refresh_button = ttk.Button(
            header,
            text="Обновить курсы",
            command=self.start_loading,
        )
        self.refresh_button.pack(side="right")

        self.status_label = ttk.Label(
            main,
            textvariable=self.status_var,
            wraplength=480,
            justify="left",
        )
        self.status_label.pack(fill="x", pady=(0, 12))

        form = ttk.LabelFrame(main, text="Параметры конвертации", padding=12)
        form.pack(fill="x", pady=(0, 12))
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        ttk.Label(form, text="Сумма:").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=4)
        self.amount_entry = ttk.Entry(form, textvariable=self.amount_var, width=24)
        self.amount_entry.grid(row=0, column=1, columnspan=3, sticky="ew", pady=4)

        self.hint_label = ttk.Label(
            form,
            textvariable=self.hint_var,
            foreground="#555555",
            wraplength=440,
            justify="left",
        )
        self.hint_label.grid(row=1, column=1, columnspan=3, sticky="w", pady=(0, 6))

        ttk.Label(form, text="Из валюты:").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=4)
        self.from_combo = ttk.Combobox(
            form,
            textvariable=self.from_var,
            state="disabled",
            width=14,
        )
        self.from_combo.grid(row=2, column=1, sticky="ew", pady=4)

        self.swap_button = ttk.Button(
            form,
            text="⇄",
            width=4,
            command=self._swap_currencies,
        )
        self.swap_button.grid(row=2, column=2, padx=8, pady=4)

        ttk.Label(form, text="В валюту:").grid(row=2, column=3, sticky="w", padx=(0, 8), pady=4)
        self.to_combo = ttk.Combobox(
            form,
            textvariable=self.to_var,
            state="disabled",
            width=14,
        )
        self.to_combo.grid(row=2, column=4, sticky="ew", pady=4)

        self.convert_button = ttk.Button(
            main,
            text="Конвертировать",
            command=self.perform_conversion,
            state="disabled",
        )
        self.convert_button.pack(fill="x", pady=(0, 8))

        self.error_label = ttk.Label(
            main,
            textvariable=self.error_var,
            foreground="#b00020",
            wraplength=480,
            justify="left",
        )
        self.error_label.pack(fill="x", pady=(0, 6))

        result_frame = ttk.LabelFrame(main, text="Результат", padding=12)
        result_frame.pack(fill="both", expand=True)

        self.result_label = ttk.Label(
            result_frame,
            textvariable=self.result_var,
            font=("Segoe UI", 13, "bold"),
            wraplength=460,
            justify="left",
        )
        self.result_label.pack(anchor="w")

        self.result_meta_label = ttk.Label(
            result_frame,
            textvariable=self.result_meta_var,
            foreground="#444444",
            wraplength=460,
            justify="left",
        )
        self.result_meta_label.pack(anchor="w", pady=(6, 0))

    def _bind_events(self) -> None:
        self.amount_var.trace_add("write", self._on_inputs_changed)
        self.from_var.trace_add("write", self._on_inputs_changed)
        self.to_var.trace_add("write", self._on_inputs_changed)
        self.amount_entry.bind("<Return>", self._on_enter_pressed)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _on_close(self) -> None:
        if self._poll_after_id is not None:
            try:
                self.root.after_cancel(self._poll_after_id)
            except tk.TclError:
                pass
            self._poll_after_id = None
        self.root.destroy()

    def _on_enter_pressed(self, _event: tk.Event) -> None:
        if str(self.convert_button.cget("state")) == "normal":
            self.perform_conversion()

    def _on_inputs_changed(self, *_args: object) -> None:
        self.result_var.set("")
        self.result_meta_var.set("")
        self.error_var.set("")
        if self.amount_var.get().strip():
            self.hint_var.set("")
        else:
            self.hint_var.set("Подсказка: введите положительное число (точка или запятая).")
        self._update_controls_state()

    def _swap_currencies(self) -> None:
        from_code = self.from_var.get()
        to_code = self.to_var.get()
        if from_code and to_code:
            self.from_var.set(to_code)
            self.to_var.set(from_code)

    def _update_controls_state(self) -> None:
        has_snapshot = self._active_snapshot is not None
        if has_snapshot and not self._is_loading:
            self.from_combo.configure(state="readonly")
            self.to_combo.configure(state="readonly")
        else:
            self.from_combo.configure(state="disabled")
            self.to_combo.configure(state="disabled")

        can_swap = has_snapshot and not self._is_loading and bool(self.from_var.get()) and bool(self.to_var.get())
        self.swap_button.configure(state="normal" if can_swap else "disabled")

        can_convert = (
            has_snapshot
            and not self._is_loading
            and bool(self.amount_var.get().strip())
            and bool(self.from_var.get())
            and bool(self.to_var.get())
        )
        self.convert_button.configure(state="normal" if can_convert else "disabled")
        self.refresh_button.configure(state="disabled" if self._is_loading else "normal")

    def _activate_snapshot(
        self,
        snapshot: RateSnapshot | None,
        *,
        is_previous: bool = False,
        is_cached: bool = False,
    ) -> None:
        self._active_snapshot = snapshot
        self._is_previous_publication = is_previous
        self._is_cached_snapshot = is_cached

        self.result_var.set("")
        self.result_meta_var.set("")
        self.error_var.set("")

        if snapshot is None:
            self.from_combo.configure(values=())
            self.to_combo.configure(values=())
            self.from_var.set("")
            self.to_var.set("")
        else:
            codes = sorted(snapshot.rates.keys())
            self.from_combo.configure(values=codes)
            self.to_combo.configure(values=codes)
            if self.from_var.get() not in snapshot.rates:
                self.from_var.set("")
            if self.to_var.get() not in snapshot.rates:
                self.to_var.set("")

        self._update_controls_state()

    def start_loading(self) -> None:
        """Запускает фоновую загрузку курсов без блокировки интерфейса."""
        self._request_seq += 1
        request_id = self._request_seq
        self._is_loading = True
        self._activate_snapshot(None)
        self.status_var.set("Загрузка курсов НБМ...")
        self._update_controls_state()

        worker = threading.Thread(
            target=self._load_worker,
            args=(request_id,),
            daemon=True,
        )
        worker.start()

        if self._poll_after_id is None:
            self._poll_after_id = self.root.after(100, self._poll_queue)

    def _load_worker(self, request_id: int) -> None:
        try:
            result = self._loader()
        except Exception as exc:
            self._queue.put((request_id, "error", exc))
        else:
            self._queue.put((request_id, "ok", result))

    def _poll_queue(self) -> None:
        self._poll_after_id = None
        while True:
            try:
                request_id, kind, payload = self._queue.get_nowait()
            except queue.Empty:
                break

            if request_id != self._request_seq:
                continue

            self._is_loading = False
            if kind == "ok":
                assert isinstance(payload, RatesLoadResult)
                self._handle_load_success(payload)
            else:
                assert isinstance(payload, Exception)
                self._handle_load_error(payload)

        if self._is_loading:
            self._poll_after_id = self.root.after(100, self._poll_queue)

    def _handle_load_success(self, result: RatesLoadResult) -> None:
        cache_warning = ""
        try:
            self._cache.save(result.snapshot)
        except OSError as exc:
            cache_warning = f" (не удалось обновить локальный кэш: {exc})"

        self._activate_snapshot(
            result.snapshot,
            is_previous=result.is_previous_publication,
            is_cached=False,
        )

        if result.is_previous_publication:
            self.status_var.set(
                f"На текущую дату ({result.requested_date}) публикация отсутствует. "
                f"Загружена предыдущая публикация от {result.snapshot.date} · "
                f"{result.snapshot.source}{cache_warning}"
            )
        else:
            self.status_var.set(
                f"Курсы загружены: {result.snapshot.date} · "
                f"{result.snapshot.source}{cache_warning}"
            )

    def _handle_load_error(self, exc: Exception) -> None:
        if isinstance(exc, NoPublicationsInRangeError):
            self._activate_snapshot(None)
            self.status_var.set(str(exc))
            return

        reason = str(exc) if isinstance(exc, RatesError) else f"Непредвиденная ошибка: {exc}"
        cached = self._cache.load()
        if cached is not None:
            self.status_var.set(f"Источник недоступен: {reason}")
            accepted = self._ask_cache_consent(
                "Источник курсов недоступен",
                (
                    f"Не удалось получить актуальные курсы.\n"
                    f"Причина: {reason}\n\n"
                    f"Найден сохранённый снимок от {cached.date} ({cached.source}).\n"
                    f"Использовать сохранённые курсы для расчётов?"
                ),
            )
            if accepted:
                self._activate_snapshot(cached, is_previous=False, is_cached=True)
                self.status_var.set(
                    f"Используется сохранённый снимок (кэш) от {cached.date} · {cached.source}"
                )
            else:
                self._activate_snapshot(None)
                self.status_var.set(
                    f"Ошибка загрузки: {reason}. Использование кэша отклонено — конвертация недоступна."
                )
            return

        self._activate_snapshot(None)
        self.status_var.set(
            f"Ошибка загрузки: {reason}. Сохранённый снимок отсутствует — конвертация недоступна."
        )

    def perform_conversion(self) -> None:
        """Проверяет ввод и рассчитывает итоговую сумму по активному снимку."""
        if self._active_snapshot is None:
            self.error_var.set("Курсы не загружены. Конвертация недоступна.")
            return

        try:
            result = convert_amount(
                self.amount_var.get(),
                self.from_var.get(),
                self.to_var.get(),
                self._active_snapshot,
            )
        except ValidationError as exc:
            self.result_var.set("")
            self.result_meta_var.set("")
            self.error_var.set(str(exc))
            return

        self.error_var.set("")
        formatted = format_converted_amount(
            result.amount,
            same_currency=(result.from_code == result.to_code),
        )
        self.result_var.set(f"{formatted} {result.to_code}")

        notes: list[str] = []
        if self._is_previous_publication:
            notes.append("предыдущая публикация")
        if self._is_cached_snapshot:
            notes.append("локальный кэш")
        suffix = f" ({', '.join(notes)})" if notes else ""
        self.result_meta_var.set(
            f"Дата курса: {result.date} · Источник: {result.source}{suffix}"
        )


def main() -> None:
    """Точка входа для запуска GUI командой `python -m converter.app`."""
    root = tk.Tk()
    CurrencyConverterApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
