"""Şablon yoxlamaları. Heç bir API çağırışı etmir."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image, ImageDraw

from smm import bot, config, db, imager


STORIES = ["az11", "az12", "az13", "az14", "az15"]


class StoryTemplates(unittest.TestCase):
    def test_menu_and_saved_keys(self):
        entries = json.loads(config.TEMPLATE_CONFIG_PATH.read_text(encoding="utf-8"))
        keyboard = bot._template_keyboard("tplaz:custom")
        keys = [b.callback_data for row in keyboard.inline_keyboard for b in row]
        az = [key for key, spec in entries.items() if spec["lang"] == "az"]
        self.assertEqual(az, [f"az{n}" for n in range(1, 16)])
        self.assertEqual(keys, [f"tplaz:custom:{key}" for key in ["auto", *az]])
        self.assertEqual(bot.AZ_TEMPLATE_ROTATION, az)
        for key in STORIES:
            self.assertIn(key, az)
            self.assertEqual(bot._resolve_template(key), key)

    def test_rotation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            config, "DB_PATH", Path(tmp) / "test.db"
        ):
            db.init()
            db.set_state("az_tpl_last", "az10")
            db.set_state("az_daily_tpl_last", "az10")
            for i, key in enumerate([*STORIES, "az1"]):
                self.assertEqual(bot._next_az_template(), key)
                plan = bot._new_batch_plan()
                self.assertEqual(plan["az_tpl"], key)
                self.assertEqual(plan["ru_tpl"], ["ru1", "ru2"][i % 2])

    def test_story_layouts(self):
        quotes = [
            "Sabahın ilk sətrini bu gün yaz",
            "Düşüncələrimizdən azad olanda özümüzü daha aydın görürük",
            "Özünə qaytardığın o kiçik diqqət sabah ən böyük sevincinə çevrilə bilər",
        ]
        for key in STORIES:
            cfg = imager._load_template_config(key)
            spec = cfg["quote"]
            font_path = str(config.TEMPLATES_DIR / cfg["font"])
            with Image.open(config.TEMPLATES_DIR / cfg["file"]) as picture:
                self.assertEqual(picture.size, (1080, 1920))
                self.assertEqual(list(picture.size), cfg["size"])
                draw = ImageDraw.Draw(picture)
                for quote in quotes:
                    with self.subTest(template=key, quote=quote):
                        font, lines, step = imager._fit_text(draw, quote, font_path, spec)
                        self.assertEqual(" ".join(lines), quote)
                        self.assertLessEqual(len(lines), spec["max_lines"])
                        self.assertLessEqual(len(lines) * step, spec["box_bottom"] - spec["box_top"])
                        for line in lines:
                            self.assertLessEqual(draw.textlength(line, font=font), spec["max_width"])

    def test_sample_lines(self):
        samples = {
            "az11": ["Dalğalar üzdədir,", "dərinlikdə sükut var"],
            "az12": ["Bəzən bir cümlədə", "öz ömrünü", "oxuyursan"],
            "az13": ["Sabahın", "ilk sətrini", "bu gün yaz"],
            "az14": ["Duman dağın", "ucalığından", "heç nə almır"],
            "az15": ["Bir çiçəyin ətri səni", "uşaqlığına qaytara bilər"],
        }
        draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        for key, expected in samples.items():
            with self.subTest(template=key):
                cfg = imager._load_template_config(key)
                self.assertFalse(cfg["quote"]["uppercase"])
                _, lines, _ = imager._fit_text(
                    draw, " ".join(expected), str(config.TEMPLATES_DIR / cfg["font"]),
                    cfg["quote"])
                self.assertEqual(lines, expected)


class ManualSelection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.message = SimpleNamespace(chat_id=1, reply_text=AsyncMock(), edit_text=AsyncMock())
        self.query = SimpleNamespace(answer=AsyncMock(), message=self.message)
        self.update = SimpleNamespace(message=self.message, callback_query=self.query,
                                      effective_user=SimpleNamespace(id=123))
        self.context = SimpleNamespace(bot=AsyncMock(), user_data={}, args=[])
        self.enterContext(patch.object(config, "TELEGRAM_ADMIN_IDS", [123]))

    async def click(self, data):
        self.query.data = data
        await bot.on_button(self.update, self.context)
        return self.message.edit_text.await_args.kwargs.get("reply_markup")

    async def test_manual_menu_and_back(self):
        await bot.cmd_sablon(self.update, self.context)
        menu = self.message.reply_text.await_args.kwargs["reply_markup"]
        keys = [b.callback_data for row in menu.inline_keyboard for b in row]
        self.assertEqual(keys, [f"pick:az{n}" for n in range(1, 16)])
        await bot.cmd_start(self.update, self.context)
        start = self.message.reply_text.await_args.kwargs["reply_markup"]
        self.assertEqual(await self.click(start.inline_keyboard[0][0].callback_data), menu)
        for key in keys:
            topics = await self.click(key)
            buttons = [b.callback_data for row in topics.inline_keyboard for b in row]
            self.assertLessEqual(max(len(b.encode()) for b in buttons), 64)
            self.assertEqual(await self.click(buttons[-1]), menu)

    async def test_parallel_menus_keep_their_template(self):
        first = await self.click("pick:az14")
        second = await self.click("pick:az15")
        with patch.object(bot, "_generate_and_send", new_callable=AsyncMock) as generate:
            await self.click(first.inline_keyboard[0][0].callback_data)
            self.assertEqual(generate.await_args.args[-3:],
                             (bot.TOPIC_MENU[0][2], "az", "az14"))
            await self.click(second.inline_keyboard[-2][0].callback_data)
            self.assertEqual(generate.await_args.args[-3:], (None, "az", "az15"))

    async def test_no_unknown_or_unauthorized_selection(self):
        with patch.object(bot, "_generate_and_send", new_callable=AsyncMock) as generate:
            await self.click("tplaz:auto:az99")
            generate.assert_not_awaited()
        self.message.edit_text.reset_mock()
        self.update.effective_user.id = 321
        await bot.cmd_sablon(self.update, self.context)
        self.query.data = "pick:az14"
        await bot.on_button(self.update, self.context)
        self.message.reply_text.assert_not_awaited()
        self.message.edit_text.assert_not_awaited()
