"""
Системные потоки процесса.

Отвечает за инициализацию и управление системными потоками.
"""

import time
from typing import Dict

_IDLE_POLL_S = 0.01
_FIRST_IDLE_POLL_S = 0.001


class SystemThreads:
    """
    Управление системными потоками процесса.

    Инкапсулирует логику создания и управления системными потоками.
    """

    def __init__(self, process):
        """
        Инициализация управления потоками.

        Args:
            process: Ссылка на ProcessModule
        """
        self.process = process
        self._message_processor_worker = None

    def initialize(self):
        """Инициализация системных потоков."""
        if not self.process.worker_manager:
            return

        # Импорт ThreadConfig и ThreadPriority из нового рефакторенного модуля
        from ...worker_module import ThreadConfig, ThreadPriority

        # Основной поток обработки сообщений
        config = ThreadConfig(priority=ThreadPriority.NORMAL)
        self._message_processor_worker = self.process.worker_manager.create_worker(
            "message_processor", self._message_processing_loop, config, auto_start=True
        )

    def stop(self):
        """Остановка системных потоков."""
        if self._message_processor_worker and self.process.worker_manager:
            try:
                self.process.worker_manager.stop_worker("message_processor")
            except Exception as e:
                self.process._log_error(f"Error stopping message processor: {e}")

    def _message_processing_loop(self, stop_event, pause_event):
        """
        Цикл обработки входящих сообщений.

        Args:
            stop_event: Событие остановки
            pause_event: Событие паузы
        """
        idle_delay = _IDLE_POLL_S
        woke_ready = False
        channels = ["system", "state", "observability"]
        while not stop_event.is_set():
            if pause_event.is_set():
                time.sleep(0.1)
                continue

            try:
                # Получаем команды из system-очереди И конверты state.changed из
                # state-очереди (channel_types=['system','state']). DATA/EVENT остаются в
                # data-очереди для воркеров — устраняет гонку потоков.
                # "state": дренируется ТЕМ ЖЕ message_processor'ом — тот же
                # event_dispatcher синхронно зовёт handler state.changed. При OFF конверты
                # идут в system (как раньше), а {proc}_state пуста → опрос её = no-op,
                # поведение бит-в-бит. Процессы без state-очереди: канала нет → фильтр
                # receive его не находит, ошибок нет.
                # "observability" (Ф7.3): хвост записей приезжает своей очередью, но
                # дренируется ТЕМ ЖЕ потоком — второго потока не заводим (правило
                # «меньше слоёв»). Потолок цикла держит НЕ глубина очереди (Ф7.х.2:
                # прежнее объяснение опровергнуто замером — poll(0) без предела
                # вычерпал 2.1 млн сообщений за 88 с при in-process отправителе),
                # а ``QueueChannel.POLL_DRAIN_CEILING``: один опрос отдаёт не больше
                # потолка, остаток добирают следующие такты, system-канал опрашивается
                # первым и не голодает. Обоснование и замер — в докстринге потолка.
                messages = []
                router = self.process.router_manager
                if router:
                    messages = router.receive(
                        timeout=0.0,
                        # Диспетчер уже обработал конверт. Локальному обработчику достаточно dict.
                        return_messages=False,
                        channel_types=channels,
                    )
                    for message in messages:
                        self._handle_message(message)

                # Ответы request уже доставлены внутри receive. Пустой результат
                # возможен во время обмена, а также между двумя записями feeder.
                if messages or getattr(router, "last_receive_had_input", False) is True:
                    idle_delay = _FIRST_IDLE_POLL_S
                    woke_ready = False
                    time.sleep(0)
                else:
                    # EOF и конкурирующее чтение могут дать готовность без пакета.
                    # После такого пробуждения не зацикливаться на том же канале.
                    wait_for_input = getattr(router, "wait_for_input", None)
                    if not woke_ready and callable(wait_for_input):
                        ready = wait_for_input(_IDLE_POLL_S, channel_types=channels)
                        if type(ready) is bool:
                            woke_ready = ready
                            continue
                    woke_ready = False
                    time.sleep(idle_delay)
                    idle_delay = min(_IDLE_POLL_S, 2 * idle_delay)

            except Exception as e:
                self.process._log_error(f"Message processing error: {e}")
                time.sleep(0.1)

    def _handle_message(self, message: Dict):
        """
        Обработка входящего сообщения.

        Команды (type='command') уже обработаны в router.receive() через event_dispatcher.
        Не вызываем router.send(channel='internal') — канал 'internal' не существует.
        """
        try:
            # Команды обрабатываются в receive() -> event_dispatcher.dispatch()
            if message.get("type") == "command":
                return
            # Для других типов — при необходимости добавить логику
        except Exception as e:
            self.process._log_error(f"Message handling error: {e}")
