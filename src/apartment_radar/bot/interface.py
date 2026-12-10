import secrets
from html import escape

from aiogram import Router
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InaccessibleMessage,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from .cards import render
from .criteria import STEPS

COMMANDS = {
    "start": "Настроить поиск",
    "status": "Мой поиск и уведомления",
    "search": "Найти квартиры",
    "settings": "Изменить один параметр",
    "pause": "Приостановить уведомления",
    "resume": "Возобновить уведомления",
    "reset": "Сбросить критерии",
    "help": "Список команд",
}
HELP = "Подбираю квартиры на длительный срок по вашей цене и числу комнат.\n\n" + "\n".join(
    f"/{name} — {label}" for name, label in COMMANDS.items()
)


def keyboard(data, rows):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=title, callback_data=f"{data['stamp']}:{action}:{index}")
                for title, action, index in row
            ]
            for row in rows
        ]
    )


async def screen(state, scene, **values):
    await state.update_data(scene=scene, stamp=secrets.randbits(48), **values)
    return await state.get_data()


class Interface:
    def __init__(self, repo, steps=STEPS):
        self.repo = repo
        self.steps = steps

    def router(self):
        router = Router()
        router.message.register(self.message)
        router.callback_query.register(self.callback)
        router.my_chat_member.register(self.membership)
        return router

    async def membership(self, event):
        if event.chat.type == "private":
            if event.new_chat_member.status == "kicked":
                self.repo.active(event.chat.id, False)

    async def message(self, message: Message, state: FSMContext):
        if message.chat.type != "private" or not message.from_user:
            return
        uid = message.from_user.id
        text = (message.text or "").strip()
        cmd = text.partition(" ")[0].split("@")[0].lower()
        self.repo.register(uid, message.chat.id)
        if cmd == "/help":
            await message.answer(HELP)
        elif cmd == "/start":
            await message.answer(HELP)
            await self.begin(message, state, uid)
        elif cmd == "/status":
            data = await state.get_data()
            if data.get("scene") in {"ask", "settings", "confirm"}:
                await message.answer(
                    self.profile_text(*self.repo.profile(uid))
                    + "\n\nВы редактируете критерии. Изменения вступят в силу после подтверждения."
                )
            else:
                await self.status(message, state, uid)
        elif cmd == "/pause":
            self.repo.pause(uid)
            await state.clear()
            await self.status(message, state, uid)
        elif cmd == "/resume":
            saved = self.repo.criteria(uid)
            if saved is None:
                await self.begin(message, state, uid)
            else:
                self.repo.resume(uid)
                await self.status(message, state, uid)
        elif cmd == "/reset":
            self.repo.save(uid, None)
            await state.clear()
            await message.answer("Критерии сброшены. Начать заново — /start.")
        elif cmd in {"/search", "/settings"}:
            saved = self.repo.criteria(uid)
            if saved is None:
                await self.begin(message, state, uid)
            elif cmd == "/search":
                await self.page(message, state, uid)
            else:
                await state.set_data({"draft": dict(saved)})
                await self.settings(message, state)
        else:
            data = await state.get_data()
            if data.get("scene") == "ask" and self.steps[data["index"]].kind == "number":
                try:
                    value = self.steps[data["index"]].parse(text)
                except ValueError as exc:
                    await message.answer(escape(str(exc)))
                    return
                await self.advance(message, state, data, value)
            else:
                await message.answer("Используйте кнопки под вопросом или команду /help.")

    async def begin(self, message, state, uid):
        await state.set_data({"draft": dict(self.repo.criteria(uid) or {}), "single": False})
        await self.ask(message, state, 0)

    def profile_text(self, saved, enabled):
        lines = ["<b>Мой поиск</b>"]
        if saved is None:
            lines.append("Сначала выберите цену и комнаты. Уведомления выключены.")
        else:
            lines.append("Квартира целиком на длительный срок")
            for step in self.steps:
                value = saved.get(step.name)
                label = "Цена в месяц без КУ" if step.name == "max_price" else step.label
                lines.append(
                    escape(label)
                    + " — "
                    + (escape(step.describe(value)) if value is not None else "не важно")
                )
            lines.append("🔔 Уведомления включены" if enabled else "🔕 Уведомления на паузе")
        return "\n".join(lines)

    async def status(self, message, state, uid):
        data = await screen(state, "status")
        saved, enabled = self.repo.profile(uid)
        if saved is None:
            rows = [[("Настроить поиск", 12, 0)]]
        else:
            toggle = ("Поставить на паузу", 10, 0) if enabled else ("Включить уведомления", 11, 0)
            rows = [[("Найти квартиры", 6, 0), ("Изменить критерии", 4, 0)], [toggle]]
        await message.answer(self.profile_text(saved, enabled), reply_markup=keyboard(data, rows))

    async def ask(self, message, state, index):
        step = self.steps[index]
        options = list(step.choices(self.repo))
        data = await screen(state, "ask", index=index, options=options, offset=0)
        await message.answer(step.prompt, reply_markup=self.answers(data))

    def answers(self, data):
        step = self.steps[data["index"]]
        selected = data["draft"].get(step.name)
        rows = []
        start, options = data["offset"], data["options"]
        if step.kind != "number":
            for index in range(start, min(start + 8, len(options))):
                value = options[index]
                checked = value in (selected or []) if step.kind == "multi" else value == selected
                title = "Студия" if value == "студия" else str(value)
                rows.append([(("✅ " if checked else "") + title, 1, index)])
            nav = []
            if start:
                nav.append(("Назад", 8, start - 8))
            if start + 8 < len(options):
                nav.append(("Далее", 8, start + 8))
            if nav:
                rows.append(nav)
        rows.append([(("✅ " if step.kind == "multi" and not selected else "") + "Не важно", 0, 0)])
        if step.kind == "multi":
            rows.append([("Готово", 2, 0)])
        return keyboard(data, rows)

    async def advance(self, message, state, data, value):
        draft = dict(data["draft"])
        draft[self.steps[data["index"]].name] = value
        await state.update_data(draft=draft)
        if data.get("single") or data["index"] + 1 == len(self.steps):
            data = await screen(state, "confirm")
            parts = [s.describe(draft[s.name]) for s in self.steps if draft.get(s.name) is not None]
            summary = "Ищу: " + escape(", ".join(parts) or "любая цена и формат")
            await message.answer(
                summary
                + "\nНажмите «Искать», чтобы получать новые совпадения. Остановить рассылку — /pause.",
                reply_markup=keyboard(data, [[("Искать", 3, 0), ("Изменить", 4, 0)]]),
            )
        else:
            await self.ask(message, state, data["index"] + 1)

    async def settings(self, message, state):
        data = await screen(state, "settings", single=True)
        rows = [[(s.label, 5, i)] for i, s in enumerate(self.steps)]
        await message.answer("Какой параметр изменить?", reply_markup=keyboard(data, rows))

    async def callback(self, query: CallbackQuery, state: FSMContext):
        try:
            await query.answer()
        except TelegramBadRequest:
            return
        uid, message = query.from_user.id, query.message
        if (
            not message
            or isinstance(message, InaccessibleMessage)
            or message.chat.type != "private"
            or message.chat.id != uid
        ):
            return
        data = await state.get_data()
        try:
            stamp, action, index = map(int, (query.data or "").split(":"))
        except ValueError:
            return
        if data.get("stamp") != stamp:
            if self.repo.criteria(uid) is None and not data:
                await self.begin(message, state, uid)
            return
        scene = data["scene"]
        if scene == "ask":
            await self.choice(message, state, data, action, index)
        elif scene == "settings" and action == 5 and 0 <= index < len(self.steps):
            await self.ask(message, state, index)
        elif scene == "confirm":
            if action == 3:
                self.repo.save(uid, data["draft"])
                await self.page(message, state, uid)
            elif action == 4:
                await self.settings(message, state)
        elif scene in {"page", "status"}:
            if action == 9:
                await self.status(message, state, uid)
            elif scene == "status" and action == 12:
                await self.begin(message, state, uid)
            elif scene == "status" and action in {10, 11}:
                if action == 10:
                    self.repo.pause(uid)
                elif self.repo.criteria(uid) is not None:
                    self.repo.resume(uid)
                await self.status(message, state, uid)
            elif action == 4:
                await state.update_data(draft=dict(self.repo.criteria(uid) or {}))
                await self.settings(message, state)
            elif action in (6, 7):
                mode = "unknown" if action == 7 else "matches"
                cursor = data["cursor"] if scene == "page" and mode == data["mode"] else None
                await self.page(message, state, uid, mode, cursor)

    async def choice(self, message, state, data, action, index):
        step = self.steps[data["index"]]
        options = data["options"]
        if action == 8 and 0 <= index < len(options):
            data["offset"] = index
        elif action == 0 and step.kind != "multi":
            await self.advance(message, state, data, None)
            return
        elif action == 2 and step.kind == "multi":
            await self.advance(message, state, data, step.parse(data["draft"].get(step.name) or []))
            return
        elif action == 1 and step.kind == "list" and 0 <= index < len(options):
            await self.advance(message, state, data, step.parse(options[index]))
            return
        elif step.kind == "multi" and (action == 0 or action == 1 and 0 <= index < len(options)):
            selected = set(data["draft"].get(step.name) or [])
            if action == 0:
                selected.clear()
            else:
                selected.symmetric_difference_update([options[index]])
            data["draft"][step.name] = [v for v in options if v in selected]
        else:
            return
        await state.set_data(data)
        try:
            await message.edit_reply_markup(reply_markup=self.answers(data))
        except TelegramBadRequest as exc:
            if "message is not modified" not in exc.message.lower():
                raise

    async def page(self, message, state, uid, mode="matches", cursor=None):
        criteria = self.repo.criteria(uid)
        if criteria is None:
            await self.begin(message, state, uid)
            return
        cards, more, unknown = self.repo.page(uid, criteria, self.steps, mode, cursor)
        sent = 0
        for card in cards:
            if not self.repo.reserve(uid, card.id):
                continue
            try:
                await message.answer(render(card))
            except (TelegramForbiddenError, TelegramBadRequest, TelegramRetryAfter):
                self.repo.delivery(uid, card.id, None)
                raise
            except (TelegramNetworkError, TelegramServerError):
                self.repo.delivery(uid, card.id, "uncertain")
                raise
            self.repo.delivery(uid, card.id, "sent")
            sent += 1
            if mode == "unknown":
                unknown -= 1
        data = await screen(state, "page", mode=mode, cursor=cards[-1].cursor if cards else cursor)
        rows = []
        if more:
            rows.append([("Показать ещё", 7 if mode == "unknown" else 6, 0)])
        if mode == "matches" and unknown:
            rows.append([(f"Без параметров ({unknown})", 7, 0)])
        rows.append([("Изменить критерии", 4, 0)])
        rows.append([("Мой поиск", 9, 0)])
        if sent:
            footer = "Ручная проверка" if mode == "unknown" else "Подходящие квартиры"
            footer += f" · показано {sent}"
        else:
            footer = (
                "Новых карточек для ручной проверки нет."
                if mode == "unknown"
                else "Новых подходящих квартир пока нет."
            )
        await message.answer(
            self.profile_text(*self.repo.profile(uid)) + "\n\n" + footer,
            reply_markup=keyboard(data, rows),
        )
