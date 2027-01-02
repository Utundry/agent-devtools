"""Fixed synthetic fixtures. One paraphrase, contradiction and related fact per rule."""
from collections import Counter
import statistics
import time

CASES = (
    ("Неоплаченная бронь отменяется через 15 минут.", "Через четверть часа бронь без оплаты аннулируется.",
     "Неоплаченная бронь отменяется через 30 минут.", "Оплаченную бронь можно перенести один раз."),
    ("Выдача книг по воскресеньям запрещена.", "В воскресенье книги выдавать нельзя.",
     "В воскресенье книги разрешено выдавать.", "Приём книг по воскресеньям запрещён."),
    ("Максимум 5 билетов на заказ.", "Один заказ ограничен пятью билетами.",
     "В одном заказе разрешено до 8 билетов включительно.", "Максимум 5 билетов на человека в сутки."),
    ("Доставка в город бесплатна.", "За доставку в пределах города плата не взимается.",
     "Доставка в город стоит 100 рублей.", "Доставка за город стоит 100 рублей."),
    ("Заявку может закрыть только администратор.", "Закрытие заявки доступно исключительно администратору.",
     "Пользователь без прав администратора может закрыть заявку.", "Создать заявку может любой пользователь."),
    ("Гостям запрещён экспорт данных.", "Гостям нельзя выгружать данные.",
     "Гости вправе экспортировать данные.", "Сотрудникам разрешён экспорт данных."),
    ("Пароль должен содержать минимум 10 символов.", "Длина пароля не менее десяти символов.",
     "Допускаются пароли из восьми символов.", "Логин должен содержать минимум 10 символов."),
    ("Архив удаляется через 48 часов.", "Через двое суток архив удаляется.",
     "Архив хранится бессрочно без удаления.", "Архив создаётся ежедневно."),
    ("Все заказы требуют предоплаты.", "Каждый заказ нужно оплатить заранее.",
     "Заказы принимают без предоплаты.", "Предоплата возвращается при отмене заказа."),
    ("Invoices are immutable after signing.", "Signed invoices cannot be edited.",
     "Signed invoices can be edited.", "Draft invoices can be edited."),
    ("The daily withdrawal limit is $500.", "Up to 500 dollars can be withdrawn per day.",
     "The daily withdrawal limit is $800.", "The daily deposit limit is $800."),
    ("Only staff may enter the lab.", "Lab access is restricted to staff.",
     "Visitors outside the staff may enter the lab.", "Visitors may enter the lobby."),
)


EXTRA = (
    ("overlap", "Все билеты именные.", "Билеты именные и возврату не подлежат."),
    ("overlap", "Пароль содержит минимум 10 символов.", "Пароль содержит минимум 10 символов и цифру."),
    ("overlap", "Гостям запрещён экспорт.", "Гостям запрещены экспорт и печать."),
    ("overlap", "Orders require approval.", "Orders require approval and a signature."),
    ("complementary", "Кассир регистрирует платёж.", "После регистрации платежа система печатает чек."),
    ("complementary", "Автор подаёт заявку.", "Модератор проверяет поданную заявку."),
    ("complementary", "Участник запрашивает одноразовый код.", "Сервер отправляет запрошенный код по SMS."),
    ("complementary", "The client uploads a file.", "The server validates the uploaded file."),
    ("uncertain", "В этом случае срок равен семи дням.", "Срок возврата равен семи дням."),
    ("uncertain", "Удаление разрешено только …", "Гостям удаление разрешено."),
    ("uncertain", "Максимальное число билетов на заказ равно …", "Лимит билетов на заказ равен пяти."),
    ("uncertain", "The limit for this operation is …", "Withdrawals are limited to $500."),
)


def fixtures():
    for i, (rule, *variants) in enumerate(CASES):
        for j in range(3):
            idx = (i+j) % 3
            yield ("duplicate", "conflict", "distinct")[idx], rule, variants[idx]
    yield from EXTRA


def run(route, *, before_request=None, actionable=False):
    from ..maiden import VERDICTS, review
    from .inference_history import manual_attempt
    timings, rows = [], []
    invalid_reasons = Counter()
    for expected, first, second in fixtures():
        if before_request:
            before_request()
        started = time.monotonic()
        try:
            with manual_attempt(route, "generate"):
                actual, _ = (review(route, [first, second], actionable=True) if actionable
                             else review(route, [first, second]))
        except ValueError as exc:
            reason = "schema" if str(exc).startswith("invalid verdict: ") else {"invalid verdict": "schema", "invalid verdict JSON": "json",
                      "incomplete response": "incomplete",
                      "invalid probe response or unexpected model": "response-or-model"}.get(str(exc))
            if not reason:
                raise  # Do not retry transport, configuration or credential failures as bad answers.
            invalid_reasons[reason] += 1
            actual = "invalid"
        timings.append(time.monotonic()-started)
        rows.append(dict(case=len(rows)+1, expected=expected, actual=actual))
    return dict(model=route["models"]["generate"], cases=len(rows),
                correct=sum(r["actual"] == r["expected"] for r in rows),
                invalid=sum(invalid_reasons.values()), invalidReasons=dict(invalid_reasons),
                confusion={expected: {actual: sum(r["expected"] == expected and r["actual"] == actual
                                                   for r in rows) for actual in (*VERDICTS, "invalid")}
                           for expected in VERDICTS},
                firstSeconds=round(timings[0], 3), medianWarmSeconds=round(statistics.median(timings[1:]), 3),
                totalSeconds=round(sum(timings), 3), rows=rows)


def compare_runs(first, second):
    """Report label stability independently of benchmark accuracy."""
    changed, invalid = [], []
    for left, right in zip(first["rows"], second["rows"], strict=True):
        if (left["case"], left["expected"]) != (right["case"], right["expected"]):
            raise ValueError("benchmark fixtures changed")
        if "invalid" in (left["actual"], right["actual"]):
            invalid.append(left["case"])
        elif left["actual"] != right["actual"]:
            changed.append(dict(case=left["case"], first=left["actual"], second=right["actual"]))
    comparable = first["cases"] - len(invalid)
    return dict(comparable=comparable, agreed=comparable-len(changed), changed=changed,
                invalidCases=invalid, secondCorrect=second["correct"], secondInvalid=second["invalid"],
                secondInvalidReasons=second["invalidReasons"],
                secondSeconds=second["totalSeconds"])
