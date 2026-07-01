"""
Hermes — маркетинговый бот для сети клиник Дельта / Зубная Формула
Читает Google Sheets, делает сводки через Claude, отправляет в Telegram
"""

import os
import logging
import asyncio
import time
from datetime import datetime
from dotenv import load_dotenv

from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes
from groq import Groq

load_dotenv()

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ─── Конфиг ───────────────────────────────────────────────────────────────────
TELEGRAM_TOKEN = os.getenv('TELEGRAM_TOKEN')
ADMIN_ID = int(os.getenv('TELEGRAM_ADMIN_ID'))
GROQ_KEY = os.getenv('GROQ_API_KEY')
SPREADSHEET_ID = os.getenv('SPREADSHEET_ID')
SHEET_NAME = os.getenv('SHEET_NAME', 'Сводка')
MORNING_HOUR = int(os.getenv('MORNING_REPORT_HOUR', 8))
MORNING_MINUTE = int(os.getenv('MORNING_REPORT_MINUTE', 0))

groq_client = Groq(api_key=GROQ_KEY)

# ─── Google Sheets ─────────────────────────────────────────────────────────────
def get_sheets_data():
    """Читает данные из Google Sheets и возвращает весь CSV как текст"""
    import urllib.request
    import csv
    import io

    url = f"https://docs.google.com/spreadsheets/d/{SPREADSHEET_ID}/export?format=csv&gid=1096157441"
    
    try:
        req = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0'
        })
        with urllib.request.urlopen(req, timeout=15) as response:
            content = response.read().decode('utf-8')
        
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)
        logger.info(f"Таблица прочитана: {len(rows)} строк")
        if rows:
            logger.info(f"Первая строка: {rows[0][:5]}")
        return rows
    except Exception as e:
        logger.error(f"Ошибка чтения Google Sheets: {e}")
        return None


def parse_sheet_data(rows):
    """Парсит строки таблицы в читаемый структурированный текст для AI"""
    if not rows:
        return "Данные недоступны"

    logger.info(f"Всего строк в таблице: {len(rows)}")
    for i, row in enumerate(rows[:10]):
        logger.info(f"Строка {i}: {row[:6]}")

    # Колонки по порядку (индексы 0-12 = данные за день)
    # 0=Город, 1=Поступило, 2=Уник, 3=Целевые, 4=Нецел,
    # 5=Назначено, 6=%Назн, 7=ДРР, 8=Пришло, 9=Купившие,
    # 10=Конв%, 11=Доходимость%, 12=Оборот, 13=Ср.чек (накопит. начинается с ~14)
    
    COL = {
        0: "Город",
        1: "Лидов поступило",
        2: "Уникальных лидов",
        3: "Целевых лидов",
        4: "Нецелевых лидов",
        5: "Назначено из лидов",
        6: "% назначений",
        7: "ДРР (доля рекламных расходов)",
        8: "Пришло пациентов",
        9: "Купившие (подписали договор)",
        10: "Конверсия лид→покупка",
        11: "Доходимость (запись→приход)",
        12: "Оборот за день",
        13: "Средний чек"
    }

    cities = [
        'Сургут', 'Тольятти', 'Оренбург', 'Казань', 'Иркутск',
        'Саратов', 'Пермь', 'Калининград', 'Воронеж', 'Челябинск',
        'Красноярск', 'Кемерово', 'Барнаул', 'Томск', 'Новосибирск',
        'Новокузнецк', 'Уфа'
    ]
    totals = ['Итого ВФО', 'Итого ЦФО', 'Итого СФО', 'ВСЕГО']

    city_rows = []
    total_rows = []

    for row in rows:
        if not row or not row[0]:
            continue
        cell = str(row[0]).strip()
        if any(c in cell for c in cities):
            city_rows.append(row)
        elif any(t in cell for t in totals):
            total_rows.append(row)

    def format_city(row):
        """Форматирует одну строку города в читаемый текст"""
        padded = list(row) + [''] * (14 - len(row))
        city = padded[0]
        lines = [f"\n📍 {city}:"]
        for idx in range(1, 14):
            val = str(padded[idx]).strip()
            if val and val != '0' and val != '0%':
                lines.append(f"  {COL[idx]}: {val}")
            elif val == '0' or val == '0%':
                lines.append(f"  {COL[idx]}: {val} ⚠️")
        return "\n".join(lines)

    date_str = str(rows[0][0]).strip() if rows else datetime.now().strftime('%d.%m.%Y')
    text = f"МАРКЕТИНГОВАЯ СВОДКА ЗА {date_str}\n"
    text += "=" * 60 + "\n"

    # Итоги по сети
    for row in total_rows:
        if 'ВСЕГО' in str(row[0]):
            padded = list(row) + [''] * (14 - len(row))
            text += f"\nИТОГО ПО СЕТИ:\n"
            text += f"  Лидов: {padded[1]} | Пришло: {padded[8]} | Купили: {padded[9]}\n"
            text += f"  Конверсия: {padded[10]} | Доходимость: {padded[11]}\n"
            text += f"  Оборот: {padded[12]} | Ср.чек: {padded[13]}\n"
            break

    # По регионам
    vfo = ['Сургут', 'Тольятти', 'Оренбург', 'Казань', 'Иркутск']
    cfo = ['Саратов', 'Пермь', 'Калининград', 'Воронеж', 'Челябинск']
    sfo = ['Красноярск', 'Кемерово', 'Барнаул', 'Томск', 'Новосибирск', 'Новокузнецк']

    for region_name, region_cities in [("ВФО", vfo), ("ЦФО", cfo), ("СФО", sfo)]:
        region_rows = [r for r in city_rows if any(c in str(r[0]) for c in region_cities)]
        if region_rows:
            text += f"\n{'='*40}\n🗺️ РЕГИОН {region_name}\n{'='*40}"
            for row in region_rows:
                text += format_city(row)

    return text


# ─── Claude ───────────────────────────────────────────────────────────────────
def ask_claude(data_text: str, question: str) -> str:
    """Отправляет данные и вопрос в Groq, получает ответ"""
    
    system_prompt = """Ты — аналитик маркетинга федеральной стоматологической сети (бренды Дельта и Зубная Формула, 16 городов, 3 региона: СФО, ЦФО, ВФО).

Термины:
- ДРР (Доля Рекламных Расходов) — % от выручки потраченный на рекламу. Чем ниже — тем лучше. Норма < 30%.
- Конв% — конверсия из лида в покупку. Норма > 25%.
- Доходимость% — % пациентов записавшихся и пришедших на приём. Норма > 50%.
- Пришло — реальные визиты в клинику за день.
- Купившие — начали лечение (подписали договор).
- Ср. чек — средний чек покупающего пациента.

Формат ответов:
- Кратко, по делу, без воды
- Выдели проблемные города (низкая конверсия, высокий ДРР, мало пациентов)
- Выдели лидеров
- Используй эмодзи для наглядности: ✅ хорошо, ⚠️ внимание, 🔴 проблема
- Пиши на русском"""

    response = groq_client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        max_tokens=1500,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Данные из таблицы:\n\n{data_text}\n\nЗадача: {question}"}
        ]
    )
    
    return response.choices[0].message.content


# ─── Отчёты ───────────────────────────────────────────────────────────────────
def generate_morning_report() -> str:
    """Генерирует утренний дайджест"""
    rows = get_sheets_data()
    if not rows:
        return "⚠️ Не удалось получить данные из таблицы"
    
    data_text = parse_sheet_data(rows)
    today = datetime.now().strftime('%d.%m.%Y')
    
    report = ask_claude(
        data_text,
        f"""Сделай утренний дайджест на основе данных которые я передал.

Данные уже есть — по каждому городу указаны лиды, пришло, купили, конверсия, ДРР, оборот.
Используй ТОЛЬКО те цифры которые есть в данных. Не пиши "нет данных" если цифры переданы.

Структура ответа:
1. ОБЩАЯ СВОДКА — сложи вручную: суммарно лидов, пришло, купили по всем городам из данных
2. ЛИДЕРЫ ДНЯ — топ-3 города где конверсия (лид→покупка) наибольшая
3. ПРОБЛЕМНЫЕ ЗОНЫ — города где конверсия 0% или доходимость 0%
4. ДРР АЛЕРТ — города где ДРР > 35% (если данные есть)
5. ОДИН ВЫВОД — главный вопрос на сегодня для руководителя

Будь краток. Максимум 25 строк. Используй эмодзи."""
    )
    
    return f"🌅 *Утренний дайджест {today}*\n\n{report}"


def generate_quick_summary() -> str:
    """Быстрая сводка по запросу"""
    rows = get_sheets_data()
    if not rows:
        return "⚠️ Не удалось получить данные из таблицы"
    
    data_text = parse_sheet_data(rows)
    
    return ask_claude(
        data_text,
        "Дай краткую сводку по всем регионам (ВФО, ЦФО, СФО): лиды, конверсия, оборот. Выдели 2-3 ключевых момента."
    )


def generate_region_report(region: str) -> str:
    """Отчёт по конкретному региону или городу"""
    rows = get_sheets_data()
    if not rows:
        return "⚠️ Не удалось получить данные из таблицы"
    
    data_text = parse_sheet_data(rows)
    
    return ask_claude(
        data_text,
        f"Сделай детальный анализ по {region}: динамика лидов, конверсия, доходимость, ДРР, оборот. Что хорошо, что плохо, что делать."
    )


def check_alerts() -> str:
    """Проверяет критические показатели и возвращает алерты"""
    rows = get_sheets_data()
    if not rows:
        return None
    
    data_text = parse_sheet_data(rows)
    
    result = ask_claude(
        data_text,
        """Проверь критические показатели. Выведи ТОЛЬКО если есть реальные проблемы:
- Города где конверсия = 0% (нет ни одной покупки)
- Города где ДРР > 50%  
- Города где доходимость < 30%

Если всё в норме — ответь только: "норма"
Если есть проблемы — кратко перечисли город и показатель."""
    )
    
    if "норма" in result.lower():
        return None
    return f"🚨 *Алерты*\n\n{result}"


# ─── Telegram handlers ────────────────────────────────────────────────────────
def admin_only(func):
    """Декоратор: только для администратора"""
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if update.effective_user.id != ADMIN_ID:
            await update.message.reply_text("⛔ Нет доступа")
            return
        return await func(update, context)
    return wrapper


@admin_only
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = """👋 *Hermes* — твой маркетинговый аналитик

Команды:
/сводка — быстрый отчёт по всей сети
/утро — полный утренний дайджест
/регион [название] — отчёт по городу или округу
/алерты — проверить критические показатели
/помощь — эта справка

Или просто напиши вопрос: _"как дела в Барнауле?"_"""
    
    await update.message.reply_text(text, parse_mode='Markdown')


@admin_only
async def cmd_svodka(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("⏳ Читаю таблицу...")
    report = generate_quick_summary()
    await update.message.reply_text(report, parse_mode='Markdown')


@admin_only
async def cmd_utro(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("⏳ Готовлю утренний дайджест...")
    report = generate_morning_report()
    await update.message.reply_text(report, parse_mode='Markdown')


@admin_only
async def cmd_region(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Укажи регион: /регион Барнаул")
        return
    
    region = ' '.join(context.args)
    await update.message.reply_text(f"⏳ Анализирую {region}...")
    report = generate_region_report(region)
    await update.message.reply_text(report, parse_mode='Markdown')


@admin_only
async def cmd_alerts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("⏳ Проверяю показатели...")
    alerts = check_alerts()
    if alerts:
        await update.message.reply_text(alerts, parse_mode='Markdown')
    else:
        await update.message.reply_text("✅ Всё в норме, критических проблем нет")


@admin_only
async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await cmd_start(update, context)


@admin_only
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Свободный вопрос — Claude отвечает на основе данных таблицы"""
    question = update.message.text
    
    await update.message.reply_text("⏳ Думаю...")
    
    rows = get_sheets_data()
    if not rows:
        await update.message.reply_text("⚠️ Не удалось получить данные из таблицы")
        return
    
    data_text = parse_sheet_data(rows)
    answer = ask_claude(data_text, question)
    
    await update.message.reply_text(answer, parse_mode='Markdown')


# ─── Планировщик ──────────────────────────────────────────────────────────────
def run_scheduler(app):
    """Запускает планировщик в отдельном потоке"""
    
    async def send_morning():
        report = generate_morning_report()
        await app.bot.send_message(
            chat_id=ADMIN_ID,
            text=report,
            parse_mode='Markdown'
        )
        logger.info("Утренний отчёт отправлен")

    def morning_job():
        asyncio.run(send_morning())

    schedule.every().day.at(f"{MORNING_HOUR:02d}:{MORNING_MINUTE:02d}").do(morning_job)
    
    logger.info(f"Планировщик запущен. Утренний отчёт в {MORNING_HOUR:02d}:{MORNING_MINUTE:02d}")
    
    while True:
        schedule.run_pending()
        time.sleep(60)


# ─── Запуск ───────────────────────────────────────────────────────────────────

async def send_morning_job(context):
    """Async job для утреннего отчёта через job_queue"""
    report = generate_morning_report()
    await context.bot.send_message(
        chat_id=ADMIN_ID,
        text=report,
        parse_mode='Markdown'
    )


def main():
    if not TELEGRAM_TOKEN or TELEGRAM_TOKEN == 'сюда_вставь_токен_от_BotFather':
        print("❌ Заполни TELEGRAM_TOKEN в файле .env")
        return
    
    if not GROQ_KEY or GROQ_KEY == 'сюда_вставь_ключ_от_groq':
        print("❌ Заполни GROQ_API_KEY в файле .env")
        return

    print("🚀 Hermes запускается...")
    
    app = Application.builder().token(TELEGRAM_TOKEN).build()
    
    # Команды (поддержка и русских и английских)
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("svodka", cmd_svodka))
    app.add_handler(CommandHandler("utro", cmd_utro))
    app.add_handler(CommandHandler("region", cmd_region))
    app.add_handler(CommandHandler("alerts", cmd_alerts))
    
    # Свободные вопросы
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    
    print(f"✅ Hermes работает. Утренний отчёт в {MORNING_HOUR:02d}:{MORNING_MINUTE:02d}")
    print("Открой Telegram и напиши боту /start")

    # Планировщик через job_queue (совместимо с Python 3.14)
    app.job_queue.run_daily(
        send_morning_job,
        time=datetime.now().replace(
            hour=MORNING_HOUR, minute=MORNING_MINUTE, second=0, microsecond=0
        ).time()
    )

    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == '__main__':
    main()
