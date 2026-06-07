import time
import json
import traceback
from openai import AsyncOpenAI
from config import OPENAI_API_KEY

client = AsyncOpenAI(api_key=OPENAI_API_KEY)

_cache: dict[int, tuple[float, dict]] = {}
CACHE_TTL = 3600

def _stratified_sample(messages: list[dict], n_early=50, n_mid=50, n_recent=100) -> list[dict]:
    total = len(messages)
    if total <= n_early + n_mid + n_recent:
        return messages

    third = total // 3
    early  = messages[:third]
    mid    = messages[third : third * 2]
    recent = messages[third * 2:]

    def pick(lst, n):
        if len(lst) <= n:
            return lst
        step = len(lst) / n
        return [lst[int(i * step)] for i in range(n)]

    return pick(early, n_early) + pick(mid, n_mid) + pick(recent, n_recent)

def _build_prompt(chat_name: str, analytics: dict, all_messages: list[dict], user_context: str = "") -> str:
    sample = _stratified_sample(all_messages, n_early=50, n_mid=50, n_recent=100)
    total_msgs_count = len(all_messages)

    sample_msgs = []
    prev_date = None
    for m in sample:
        sent_at = m.get("sent_at", "")
        if hasattr(sent_at, "isoformat"):
            sent_at = sent_at.isoformat()
        sent_at = str(sent_at) if sent_at else ""
        date_str = sent_at[:10] if sent_at else ""
        if date_str and date_str != prev_date:
            sample_msgs.append(f"\n── {date_str} ──")
            prev_date = date_str
        who = "Я" if m.get("is_outgoing") else chat_name
        text = (m.get("text") or "").strip()
        if text:
            sample_msgs.append(f"{who}: {text[:300]}")

    messages_block = "\n".join(sample_msgs) if sample_msgs else "(нет текстовых сообщений)"
    coverage_note = f"показано {len(sample)} из {total_msgs_count} сообщений — равномерная выборка из ВСЕЙ истории"

    total       = analytics.get("total_messages", 0)
    days_active = analytics.get("days_active", 0)
    avg_per_day = analytics.get("avg_per_day", 0)
    outgoing    = analytics.get("outgoing", 0)
    incoming    = analytics.get("incoming", 0)
    conv_me     = analytics.get("conv_me", 0)
    conv_them   = analytics.get("conv_them", 0)
    avg_resp_me   = analytics.get("avg_response_me_min")
    avg_resp_them = analytics.get("avg_response_them_min")
    ignore_me   = analytics.get("ignore_me", 0)
    ignore_them = analytics.get("ignore_them", 0)
    ghost_periods     = analytics.get("ghost_periods", [])
    monthly           = analytics.get("monthly_initiative", [])
    initiative_trend  = analytics.get("initiative_trend", "")
    deleted     = analytics.get("deleted_count", 0)
    top_words   = analytics.get("top_words", [])[:20]
    by_day      = analytics.get("by_day", [])

    freq_note = ""
    if len(by_day) >= 14:
        half = len(by_day) // 2
        avg_first  = sum(d["count"] for d in by_day[:half]) / max(half, 1)
        avg_second = sum(d["count"] for d in by_day[half:]) / max(len(by_day) - half, 1)
        if avg_first > 0:
            change_pct = (avg_second - avg_first) / avg_first * 100
            if abs(change_pct) > 15:
                direction = "выросла" if change_pct > 0 else "снизилась"
                freq_note = f"Частота переписки {direction} на {abs(change_pct):.0f}% во второй половине периода."

    monthly_str = ""
    if monthly:
        monthly_str = "Инициатива по месяцам (я / собеседник):\n"
        for m in monthly[-8:]:
            monthly_str += f"  {m['month']}: я={m['me']}, {chat_name}={m['them']}\n"

    ghost_str = ""
    if ghost_periods:
        ghost_str = "Периоды молчания (>7 дней):\n"
        for g in ghost_periods[:5]:
            ghost_str += f"  {g['from']} → {g['to']} ({g['days']} дней)\n"

    top_words_str = ", ".join([w["word"] for w in top_words]) if top_words else "нет данных"

    context_block = f"\n═══ КОНТЕКСТ ═══\n{user_context.strip()}\nУЧИТЫВАЙ ЭТОТ КОНТЕКСТ при интерпретации тона, динамики и отношений.\n" if user_context.strip() else ""

    prompt = f"""Ты — беспристрастный аналитик переписок. Твоя задача — честный, жёсткий, точный анализ без прикрас.

ВАЖНО: НЕ смягчай. НЕ льсти. НЕ ищи позитив там где его нет. Если есть тревожные паттерны — называй их прямо.
Говори как умный циничный друг, который прочитал всю переписку и говорит правду в глаза.
{context_block}
Переписка: я ↔ {chat_name}. {coverage_note}.
Сообщения идут хронологически с датами — видно как менялось общение.

═══ ЦИФРЫ ═══
Всего: {total} сообщений за {days_active} дней (среднее {avg_per_day:.1f}/день)
Мои: {outgoing} ({round(outgoing/max(total,1)*100)}%) | {chat_name}: {incoming} ({round(incoming/max(total,1)*100)}%)
Диалоги начинал — я: {conv_me} | {chat_name}: {conv_them}
Время ответа — я: {avg_resp_me} мин | {chat_name}: {avg_resp_them} мин
Игнорирований (>24ч без ответа) — я: {ignore_me} | {chat_name}: {ignore_them}
Удалено сообщений: {deleted}
{monthly_str}{ghost_str}{freq_note}
Тренд инициативы: {initiative_trend or 'не определён'}
Топ слова: {top_words_str}

═══ ПЕРЕПИСКА ═══
{messages_block}

═══ ВАЖНО: КОНТЕКСТ ОБЩЕНИЯ ═══
Перед анализом определи стиль общения этих людей:
• Мат, грубые слова, факи (🖕), оскорбления-приколы — у некоторых людей это НОРМАЛЬНЫЙ дружеский/романтический стиль (бантер). Это НЕ токсичность если:
  - обе стороны так общаются симметрично
  - после этого продолжают нормально разговаривать
  - нет реальной обиды в ответ (не уходят, не молчат)
  - это явно шутка по контексту
• Токсичность — это когда слова РЕАЛЬНО ранят, одна сторона давит, манипулирует, унижает без взаимности, и собеседник реагирует болью/обидой/замыканием
• Отличай: шутливое «иди нахуй» в ответ на подъёб ≠ злобное «шлюха» в момент конфликта
• Смотри на РЕАКЦИЮ: если после грубости оба смеются и продолжают — это бантер. Если один замолкает, обижается — это удар.

═══ ЧТО ИСКАТЬ ═══
Проверь наличие каждого паттерна — и назови если нашёл:
• Дисбаланс интереса (один пишет намного больше)
• Игнорирование сообщений / односложные ответы
• Манипуляции: газлайтинг, вина, давление, шантаж вниманием
• Ревность, собственничество, контроль
• Резкое охлаждение или дистанцирование (смотри по датам)
• Обесценивание ("да ладно", "не выдумывай")
• Кто чаще обрывает разговор без ответа
• Есть ли периоды когда общение резко менялось
• РЕАЛЬНЫЕ оскорбления в момент конфликта vs шутливый бантер в спокойном разговоре — это разные вещи

═══ ФОРМАТ ОТВЕТА ═══
Только валидный JSON без markdown:

{{
  "vibe": "эмодзи + слово ('🔥 интенсивно' / '🥶 отстранённо' / '😬 напряжённо' / '💫 романтично' / '😐 нейтрально' / '🎭 двойственно')",
  "tone_score": число -100..100,

  "summary": "3-5 предложений. Честный портрет: о чём говорят, какова реальная атмосфера. Конкретно, без воды.",

  "tone_evolution": "2-4 предложения. Как тон менялся от начала до конца — конкретные наблюдения по датам. Был ли перелом? Когда и почему?",

  "dynamics": "2-3 предложения. Реальный баланс сил: кто тянет, кто уклоняется, симметрично ли общение. Честно.",

  "communication_style": "2-3 предложения. Как общаются — темп, длина, эмоциональность. Различия между мной и {chat_name}.",

  "key_moments": ["3-5 конкретных наблюдений — каждое про реальный паттерн из переписки, не общие слова"],

  "tone": "1-2 предложения про текущий тон.",
  "initiative": "1-2 предложения: кто инициирует и что это реально значит.",
  "frequency": "1-2 предложения: как менялась частота, есть ли провалы.",

  "toxic_score": число 0..100 (ВАЖНО: бантер и взаимный стёб — не токсичность; токсичность = реальная манипуляция, одностороннее давление, слова которые реально ранят и обижают),
  "toxic_note": "2-3 предложения. Отдели бантер от реальной токсичности. Если мат/факи это стиль общения — скажи об этом, но укажи что реально токсично: манипуляции, давление, унижение в момент конфликта.",

  "flirt_score": число 0..100,
  "flirt_note": "2-3 предложения: флирт есть или нет, обоюдный ли, как проявляется. Учти что грубоватый стиль может маскировать флирт.",

  "green_flags": ["2-4 реально позитивных паттерна — только если они есть"],
  "red_flags": ["конкретные тревожные паттерны — если есть хоть что-то, назови. Пустой массив только если действительно всё ок"],

  "attachment_style": "1-2 предложения: кто больше нуждается в контакте, кто держит дистанцию."
}}"""

    return prompt

async def get_ai_analysis(user_id: int, chat_id: int, chat_name: str, analytics: dict, all_messages: list[dict], user_context: str = "") -> dict:
    if not OPENAI_API_KEY:
        return {"error": "OpenAI API key not configured"}

    cache_key = (user_id, chat_id, user_context.strip())
    if cache_key in _cache:
        ts, result = _cache[cache_key]
        if time.time() - ts < CACHE_TTL:
            return result

    try:
        prompt = _build_prompt(chat_name, analytics, all_messages, user_context)

        response = await client.chat.completions.create(
            model="gpt-5.2",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Ты — беспристрастный аналитик переписок. "
                        "Ты честен и прямолинеен — называешь вещи своими именами, не смягчаешь и не льстишь. "
                        "Если видишь манипуляции, дисбаланс, токсичность — говоришь об этом прямо. "
                        "Если видишь позитив — тоже говоришь. Главное — правда, а не вежливость. "
                        "Отвечаешь только валидным JSON без markdown-блоков."
                    ),
                },
                {
                    "role": "user",
                    "content": prompt,
                },
            ],
            response_format={"type": "json_object"},
            reasoning_effort="high",
            max_completion_tokens=4000,
        )

        raw = response.choices[0].message.content
        result = json.loads(raw)

        _cache[cache_key] = (time.time(), result)
        return result

    except json.JSONDecodeError as e:
        return {"error": f"JSON parse error: {e}"}
    except Exception as e:
        traceback.print_exc()
        return {"error": str(e)}
