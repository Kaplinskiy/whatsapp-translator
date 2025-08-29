import os
import time
import requests
from flask import Flask, request, jsonify
from dotenv import load_dotenv

# Загружаем переменные из .env
load_dotenv()

app = Flask(__name__)

WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN")
PHONE_NUMBER_ID = os.getenv("PHONE_NUMBER_ID")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
VERIFY_TOKEN = os.getenv("VERIFY_TOKEN", "test123")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

WA_API = f"https://graph.facebook.com/v23.0/{PHONE_NUMBER_ID}/messages"

# Короткая память для анти-спама
_last_seen = {}  # {from: (timestamp, last_text)}


def wa_send_text(to: str, text: str):
    """Отправка сообщения обратно в WhatsApp"""
    import os
    token = (os.getenv("WHATSAPP_TOKEN") or "").strip()  # читаем актуальный токен из ENV каждый раз
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json"
    }
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "text": {"body": text}
    }
    r = requests.post(WA_API, headers=headers, json=payload, timeout=20)
    app.logger.info(f"WA send → {to}: {r.status_code} {r.text[:200]}")
    r.raise_for_status()


def _looks_hebrew(s: str) -> bool:
    return any('\u0590' <= ch <= '\u05FF' for ch in s)


def translate(text: str) -> str:
    """Перевод через OpenAI"""
    target = "Russian" if _looks_hebrew(text) else "Hebrew"
    system = (
        "You are a precise, context-aware translator. "
        "Output ONLY the translation, no explanations. "
        "Preserve names, emojis, punctuation, line breaks, links and formatting."
    )
    user = f"Translate into {target}:\n{text}"

    headers = {
        "Authorization": f"Bearer {OPENAI_API_KEY}",
        "Content-Type": "application/json"
    }
    body = {
        "model": OPENAI_MODEL,
        "input": [
            {"role": "system", "content": system},
            {"role": "user", "content": user}
        ]
    }
    r = requests.post("https://api.openai.com/v1/responses",
                      headers=headers, json=body, timeout=30)
    r.raise_for_status()
    data = r.json()
    out = data.get("output_text") or data["output"][0]["content"][0]["text"]
    return out.strip()

@app.route("/health", methods=["GET"])
def health():
    import os
    t = (os.getenv("WHATSAPP_TOKEN") or "")
    oai = (os.getenv("OPENAI_API_KEY") or "")
    masked = (t[:6] + "…" + t[-4:]) if len(t) > 12 else f"len={len(t)}"
    oai_masked = (oai[:3] + "…" + oai[-4:]) if len(oai) > 12 else f"len={len(oai)}"
    return jsonify({
        "ok": True,
        "phone_number_id": PHONE_NUMBER_ID,
        "token_masked": masked,
        "token_len": len(t),
        "openai_key_masked": oai_masked,
        "openai_key_len": len(oai)
    }), 200

@app.route("/aitest", methods=["GET"])
def aitest():
    try:
        sample = "שלום עולם"  # должно перевестись на русский
        out = translate(sample)
        return jsonify({"ok": True, "input": sample, "output": out}), 200
    except Exception as e:
        import traceback
        return jsonify({"ok": False, "error": str(e), "trace": traceback.format_exc()}), 500

@app.route("/webhook", methods=["GET"])
def verify():
    """Верификация вебхука при подключении в Meta"""
    mode = request.args.get("hub.mode", "")
    token = (request.args.get("hub.verify_token") or "").strip()
    challenge = request.args.get("hub.challenge", "")

    app.logger.info(f"VERIFY TRY mode={mode}, token={repr(token)}, env={repr(VERIFY_TOKEN)}")

    if mode == "subscribe" and token == VERIFY_TOKEN:
        return challenge, 200
    return "forbidden", 403

@app.route("/graphcheck", methods=["GET"])
def graphcheck():
    import os, requests
    t = (os.getenv("WHATSAPP_TOKEN") or "").strip()
    url = f"https://graph.facebook.com/v23.0/{PHONE_NUMBER_ID}"
    r = requests.get(url,
                     params={"fields":"display_phone_number"},
                     headers={"Authorization": f"Bearer {t}"},
                     timeout=20)
    return jsonify({"status": r.status_code, "body": r.text[:400]}), r.status_code


@app.route("/selftest", methods=["POST", "GET"])
def selftest():
    """Пробная отправка сообщения на твой номер (972504537508) прямо с Render"""
    import os, requests
    t = (os.getenv("WHATSAPP_TOKEN") or "").strip()
    url = f"https://graph.facebook.com/v23.0/{PHONE_NUMBER_ID}/messages"
    payload = {
        "messaging_product": "whatsapp",
        "to": "972504537508",
        "text": {"body": "Self-test: Render → WhatsApp ✅"}
    }
    r = requests.post(url,
                      headers={"Authorization": f"Bearer {t}", "Content-Type": "application/json"},
                      json=payload,
                      timeout=20)
    return jsonify({"status": r.status_code, "body": r.text[:400]}), r.status_code

@app.route("/webhook", methods=["POST"])
def incoming():
    """Обработка входящих сообщений"""
    payload = request.get_json(silent=True) or {}
    app.logger.info(f"Incoming: {payload}")

    try:
        changes = payload["entry"][0]["changes"][0]["value"]
        msgs = changes.get("messages", [])
        if not msgs:
            return "ok", 200

        msg = msgs[0]
                msg = msgs[0]
        from_wa = msg["from"]
        app.logger.info(f"Incoming type={msg.get('type')} text={msg.get('text',{})}")

        # ТОЛЬКО текст поддерживаем
        if msg.get("type") != "text":
            wa_send_text(from_wa, "Пока поддерживаю только текстовые сообщения 🙏")
            _last_seen[from_wa] = (time.time(), None)
            return "ok", 200

        text = (msg.get("text", {}) or {}).get("body", "").strip()
        if not text:
            wa_send_text(from_wa, "Получил пустое сообщение 🤔 Отправь, пожалуйста, обычный текст.")
            _last_seen[from_wa] = (time.time(), None)
            return "ok", 200

        try:
            translated = translate(text)
        except Exception as e:
            app.logger.exception(f"Translate failed: {e}")
            wa_send_text(from_wa, "Упс, не смог перевести сообщение. Попробуй ещё раз.")
            _last_seen[from_wa] = (time.time(), text)
            return "ok", 200

        wa_send_text(from_wa, translated)
        _last_seen[from_wa] = (time.time(), text)

    except Exception as e:
        app.logger.exception(f"Handler error: {e}")
        try:
            from_wa = (
                payload.get("entry", [{}])[0]
                .get("changes", [{}])[0]
                .get("value", {})
                .get("messages", [{}])[0]
                .get("from")
            )
            if from_wa:
                wa_send_text(from_wa, "Упс, ошибка при обработке. Попробуйте ещё раз 🙏")
        except Exception:
            pass
    return "ok", 200


def sanity_check():
    import os
    t = (os.getenv("WHATSAPP_TOKEN") or "")
    try:
        url = f"https://graph.facebook.com/v23.0/{PHONE_NUMBER_ID}"
        r = requests.get(url,
                         params={"fields":"display_phone_number"},
                         headers={"Authorization": f"Bearer {t}"},
                         timeout=20)
        app.logger.info(f"[SANITY] token_len={len(t)} GET {url} → {r.status_code} {r.text[:120]}")
    except Exception as e:
        app.logger.error(f"[SANITY] failed: {e}")

if __name__ == "__main__":
    print("VERIFY_TOKEN from env:", repr(VERIFY_TOKEN))
    sanity_check()
    port = int(os.getenv("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=True)