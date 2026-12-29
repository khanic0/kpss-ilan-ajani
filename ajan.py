import html
import json
import os
import re
import subprocess
import time
from urllib.parse import urljoin

import requests
import urllib3
from bs4 import BeautifulSoup
from google import genai
from google.genai import types

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# --- AYARLAR ---
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"].strip()
TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()

MODEL_NAME = "gemini-2.5-flash"
YEDEK_MODEL_NAME = "gemini-3.5-flash-lite"
BASE_URL = "https://kamuilan.sbb.gov.tr/"
HAFIZA_DOSYASI = "gorulen_ilanlar.json"
MAX_YENI_ILAN_PER_RUN = 15

HEDEF_ILLER = [
    "ankara", "eskişehir", "kırıkkale", "çankırı", "bolu", "kırşehir",
    "aksaray", "konya", "afyonkarahisar", "yozgat", "çorum", "karabük", "kayseri"
]

BASLIK_KARALISTE = [
    "sürekli işçi", "geçici işçi", "eski hükümlü", "engelli işçi",
    "müfettiş yardımcısı", "uzman yardımcısı", "uzmanı yardımcısı",
    "denetçi yardımcısı", "kontrolör", "öğretim üyesi", "öğretim görevlisi",
    "araştırma görevlisi", "öğretim elemanı", "subay", "astsubay", "komiser",
    "hakim", "savcı", "kaymakam", "hava trafik kontrolörü", "pilot",
    "sözleşmeli mühendis", "avukat alacak", "uzman erbaş", "sözleşmeli er",
    "restoratör"
]

HEDEF_UNIVERSITE_ANAHTAR = [
    "ankara", "gazi", "hacettepe", "orta doğu", "odtü", "yıldırım beyazıt",
    "hacı bayram", "sosyal bilimler", "müzik ve güzel sanatlar", "eskişehir",
    "anadolu ün", "osmangazi", "kırıkkale", "karatekin", "abant", "ahi evran",
    "aksaray", "selçuk", "necmettin erbakan", "konya", "afyon", "bozok",
    "hitit", "karabük", "erciyes", "kayseri", "abdullah gül"
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}

if GEMINI_API_KEY.startswith("AQ."):
    client = genai.Client(vertexai=True, api_key=GEMINI_API_KEY)
else:
    client = genai.Client(api_key=GEMINI_API_KEY)


def tr_lower(metin: str) -> str:
    return metin.replace("İ", "i").replace("I", "ı").lower()


def ilan_anahtari_uret(baslik: str, tarih_etiketi: str) -> str:
    temiz = re.sub(r"[\(\)]", " ", tr_lower(baslik))
    temiz = " ".join(temiz.split())[:180]
    return f"{temiz}|{tarih_etiketi}"

def telegram_gonder(mesaj_html: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    parcalar = [mesaj_html[i:i + 3900] for i in range(0, len(mesaj_html), 3900)]
    for parca in parcalar:
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": parca,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            r = requests.post(url, json=payload, timeout=20)
            r.raise_for_status()
        except Exception:
            curl_bin = "curl.exe" if os.name == "nt" else "curl"
            res = subprocess.run(
                [
                    curl_bin, "-sS", "-X", "POST", url,
                    "-H", "Content-Type: application/json",
                    "--data-binary", "@-",
                ],
                input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                capture_output=True,
                timeout=25,
                check=True,
            )
            yanit = json.loads(res.stdout.decode("utf-8"))
            if not yanit.get("ok"):
                raise RuntimeError(f"Telegram hatası: {yanit}")
        time.sleep(0.5)


def hafiza_yukle() -> set:
    if not os.path.exists(HAFIZA_DOSYASI):
        return set()
    with open(HAFIZA_DOSYASI, "r", encoding="utf-8") as f:
        return set(json.load(f))


def hafiza_kaydet(gorulenler: set) -> None:
    liste = sorted(list(gorulenler))[-2000:]
    with open(HAFIZA_DOSYASI, "w", encoding="utf-8") as f:
        json.dump(liste, f, ensure_ascii=False, indent=2)


def sbb_ilanlari_cek(session: requests.Session) -> list[dict]:
    resp = session.get(BASE_URL, timeout=30, verify=False)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    ilanlar = []
    gorulen_anahtar = set()

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        tam_url = urljoin(BASE_URL, href)
        if not any(k in tr_lower(href) for k in ["ilandetay", "ilan_detay", "detay.aspx", "ilan/"]):
            continue

        ebeveyn = a.find_parent(["tr", "li", "article", "div"])
        ebeveyn_metin = " ".join(ebeveyn.get_text(" ", strip=True).split()) if ebeveyn else ""

        baslik = " ".join(a.get_text(" ", strip=True).split())
        if len(baslik) < 10 and ebeveyn_metin:
            baslik = ebeveyn_metin[:220]
        if len(baslik) < 10:
            continue

        tarihler = re.findall(r"\d{2}\.\d{2}\.\d{4}", ebeveyn_metin)
        tarih_etiketi = "-".join(tarihler[:2])
        anahtar = ilan_anahtari_uret(baslik, tarih_etiketi)

        if anahtar in gorulen_anahtar:
            continue

        gorulen_anahtar.add(anahtar)
        ilanlar.append({"anahtar": anahtar, "url": tam_url, "baslik": baslik})

    return ilanlar


def baslik_on_eleme(baslik: str) -> bool:
    b = tr_lower(baslik)

    if any(yasak in b for yasak in BASLIK_KARALISTE):
        return False

    if "üniversitesi" in b or "universitesi" in b:
        if not any(u in b for u in HEDEF_UNIVERSITE_ANAHTAR):
            return False

    if "belediye" in b:
        if not any(il in b for il in HEDEF_ILLER):
            return False

    return True


def ilan_icerigi_cek(session: requests.Session, url: str) -> tuple[str, list[bytes]]:
    resp = session.get(url, headers={"Referer": BASE_URL}, timeout=30, verify=False)
    resp.raise_for_status()

    ctype = resp.headers.get("Content-Type", "").lower()
    if "pdf" in ctype or resp.content[:5] == b"%PDF-":
        if len(resp.content) > 20 * 1024 * 1024:
            raise RuntimeError(f"PDF çok büyük ({len(resp.content)} bayt)")
        return "", [resp.content]

    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "nav", "footer"]):
        tag.decompose()

    metin = "\n".join(
        line.strip() for line in soup.get_text("\n").splitlines() if line.strip()
    )

    pdf_dosyalari = []
    pdf_urlleri = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if ".pdf" in tr_lower(href) or "dosya" in tr_lower(href):
            pdf_url = urljoin(url, href)
            if pdf_url not in pdf_urlleri:
                pdf_urlleri.append(pdf_url)

    for pdf_url in pdf_urlleri[:2]:
        try:
            pr = session.get(pdf_url, headers={"Referer": url}, timeout=30, verify=False)
            p_ctype = pr.headers.get("Content-Type", "").lower()
            if pr.status_code == 200 and ("pdf" in p_ctype or pr.content[:5] == b"%PDF-"):
                if len(pr.content) < 20 * 1024 * 1024:
                    pdf_dosyalari.append(pr.content)
        except Exception:
            continue

    if len(metin) < 300 and not pdf_dosyalari:
        raise RuntimeError(f"İlan içeriği okunamadı (metin: {len(metin)} krk, PDF: 0)")

    return metin[:25000], pdf_dosyalari


def ai_ile_analiz_et(baslik: str, url: str, metin: str, pdfler: list[bytes]) -> dict:
    ilan_metni_bolumu = (
        metin
        if metin.strip()
        else "(İlan içeriği ekli PDF dosyasındadır. Tüm tabloları, nitelikleri, şehirleri ve özel şartları PDF'ten eksiksiz oku.)"
    )

    prompt = f"""
Sen Türkiye'deki kamu personeli (KPSS) alımlarını analiz eden titiz bir asistansın.
Aşağıdaki aday profiline göre verilen kamu ilanını (ve ekli PDF'ini) incele ve SADECE geçerli JSON döndür.

ADAY PROFİLİ:
- Öğrenim: Ön Lisans — Bilgisayar Programcılığı mezunu (ÖSYM Nitelik Kodu: 3249).
- KPSS Puanı: KPSS P93 (Ön Lisans) = 87.7 (2026 KPSS).
- Sahip Olunan Ek Nitelik: Üniversitede bilgisayar dersleri almış olmak / MEB onaylı bilgisayar sertifikası (6225) eşdeğerliğini transkriptle karşılar.
- Sahip OLUNMAYANLAR (bunları şart koşan pozisyonları KESİNLİKLE ELE):
  * Özel Güvenlik Görevlisi Kimlik Kartı (6551 / 5188 sayılı kanun),
  * Sadece Sağlık Teknikerliği (Anestezi, Radyoloji, Tıbbi Sekreterlik vb.), Aşçılık, Çocuk Gelişimi, Harita/Tapu, İnşaat/Makine/Elektrik vb. alakasız bölümler,
  * Sadece Lisans (P3), sadece Lise (P94), Akademik kadrolar, Engelli/Eski Hükümlü, Sadece Kadın şartlı kadrolar,
  * Ağır vasıta ehliyet (D/E/CE, SRC) veya şoförlük/temizlik-bahçıvanlık işçiliği,
  * KPSS P93 taban puan şartı 87.7'den YÜKSEK olanlar (örn. en az 90 puan şartı).

HEDEF ŞEHİRLER:
- Birincil: ANKARA
- Yakın Çevre: Eskişehir, Kırıkkale, Çankırı, Bolu, Kırşehir, Aksaray, Konya, Afyonkarahisar, Yozgat, Çorum, Karabük, Kayseri.
(Not: İlan Türkiye geneli / merkez teşkilatıysa ve Ankara veya bu yakın illerde kontenjan varsa UYGUNDUR. Hiçbiri yoksa UYGUN DEĞİLDİR.)

KABUL EDİLECEK POZİSYONLAR:
1. Bilgisayar Programcılığı (3249) veya eşdeğer bilgisayar/yazılım/bilişim ön lisans mezunu isteyen Tekniker, Programcı, Bilgisayar İşletmeni, Büro Personeli, VHKİ, Bilişim Personeli.
2. Herhangi bir ön lisans mezunu (3001) + bilgisayar sertifikası/dersi şartlı Büro Personeli / VHKİ / Bilgisayar İşletmeni / Memur.
3. Ek belgesiz düz herhangi bir ön lisans (3001) Memur / Büro Personeli / Zabıt Katibi / VHKİ.
4. Alım şekli FARK ETMEZ: Mülakatsız, sözlü sınavlı (mülakatlı), yazılı/uygulamalı sınavlı HEPSİNİ kabul et ama mutlaka açıkça belirt.
5. Uygun pozisyonda yaş, B sınıfı ehliyet, vardiya, tecrübe veya YDS gibi ek şartlar varsa eleme, "ek_sartlar" alanına net yaz.

İLAN BAŞLIĞI: {baslik}
İLAN LİNKİ: {url}
İLAN METNİ:
{ilan_metni_bolumu}

DÖNDÜRÜLECEK JSON FORMATI:
{{
  "uygun": true veya false,
  "sehir_grubu": "ANKARA" veya "YAKIN_CEVRE" veya "DIGER",
  "kurum": "Kurum adı",
  "son_basvuru": "Son başvuru tarihi (bulunamazsa 'İlan metnine bakınız')",
  "basvuru_yeri": "Örn: Kariyer Kapısı / Kurum sitesi",
  "pozisyonlar": [
    {{
      "unvan": "Örn: Tekniker (Bilgisayar Programcılığı) veya Büro Personeli (3001)",
      "statu": "4/A Kadrolu / 4/B Sözleşmeli / 399 KİT",
      "sehir": "İl / İlçe",
      "kontenjan": "Sayı",
      "alim_sekli": "Mülakatsız (Sadece KPSS) / Sözlü Sınavlı (Mülakatlı) / Uygulamalı+Sözlü Sınavlı",
      "kpss_sarti": "Örn: KPSS P93 en az 70 puan",
      "ek_sartlar": "Yok veya tüm özel şartlar (yaş, cinsiyet, tecrübe, YDS, vardiya vb.)"
    }}
  ],
  "not": "Adayın 87.7 puanı açısından 1 cümlelik kısa stratejik not"
}}
"""

    icerikler = [prompt]
    for pdf_bytes in pdfler:
        icerikler.append(
            types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf")
        )

    cevap = None
    son_hata = None
    for model_adi in [MODEL_NAME, MODEL_NAME, YEDEK_MODEL_NAME]:
        try:
            cevap = client.models.generate_content(
                model=model_adi,
                contents=icerikler,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.1,
                ),
            )
            break
        except Exception as e:
            son_hata = e
            hata_str = str(e)
            if any(k in hata_str for k in ["503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED"]):
                time.sleep(8)
                continue
            raise

    if cevap is None:
        raise RuntimeError(f"Model denemeleri başarısız oldu: {son_hata}")

    ham = (cevap.text or "").strip()
    ham = re.sub(r"^```(?:json)?\s*|\s*```$", "", ham)
    return json.loads(ham)


def mesaj_formatla(veri: dict, url: str) -> str:
    etiket = "🎯 ANKARA" if veri.get("sehir_grubu") == "ANKARA" else "📍 YAKIN ÇEVRE"
    kurum = html.escape(str(veri.get("kurum", "Bilinmiyor")))
    son_basvuru = html.escape(str(veri.get("son_basvuru", "-")))
    basvuru_yeri = html.escape(str(veri.get("basvuru_yeri", "Kariyer Kapısı")))
    not_metni = html.escape(str(veri.get("not", "")))

    satirlar = [
        f"<b>{etiket} — YENİ UYGUN İLAN</b>",
        f"🏛 <b>Kurum:</b> {kurum}",
        f"📅 <b>Son Başvuru:</b> {son_basvuru}",
        f"🌐 <b>Başvuru Yeri:</b> {basvuru_yeri}",
        "",
    ]

    for p in veri.get("pozisyonlar", []):
        unvan = html.escape(str(p.get("unvan", "-")))
        statu = html.escape(str(p.get("statu", "-")))
        sehir = html.escape(str(p.get("sehir", "-")))
        kontenjan = html.escape(str(p.get("kontenjan", "-")))
        alim = html.escape(str(p.get("alim_sekli", "-")))
        kpss = html.escape(str(p.get("kpss_sarti", "-")))
        ek = html.escape(str(p.get("ek_sartlar", "Yok")))

        satirlar.append(f"▪️ <b>{unvan}</b> ({statu})")
        satirlar.append(f"   • Yer / Adet: {sehir} ({kontenjan} kişi)")
        satirlar.append(f"   • Alım Şekli: <b>{alim}</b>")
        satirlar.append(f"   • KPSS: {kpss}")
        if tr_lower(ek) not in ["yok", "-", "none", ""]:
            satirlar.append(f"   • ⚠️ <b>EK ŞART:</b> {ek}")
        satirlar.append("")

    if not_metni:
        satirlar.append(f"💡 <i>{not_metni}</i>")
    satirlar.append(
        f'🔗 <a href="{BASE_URL}">SBB Portalı</a> | '
        f'<a href="https://kariyerkapisi.gov.tr/isealim">Kariyer Kapısı</a>'
    )

    return "\n".join(satirlar)


def main():
    gorulenler = hafiza_yukle()
    session = requests.Session()
    session.headers.update(HEADERS)

    try:
        tum_ilanlar = sbb_ilanlari_cek(session)
    except Exception as e:
        telegram_gonder(
            f"⚠️ <b>KPSS Ajanı Hatası:</b> SBB portalına bağlanılamadı.\n<code>{html.escape(str(e))}</code>"
        )
        raise

    if len(tum_ilanlar) == 0:
        telegram_gonder(
            "⚠️ <b>KPSS Ajanı Uyarısı:</b> SBB sayfasından hiç ilan linki çekilemedi. Site HTML yapısı değişmiş olabilir!"
        )
        return

    yeni_aday_ilanlar = []
    for ilan in tum_ilanlar:
        if ilan["anahtar"] in gorulenler:
            continue
        if baslik_on_eleme(ilan["baslik"]):
            yeni_aday_ilanlar.append(ilan)
        else:
            gorulenler.add(ilan["anahtar"])

    print(f"Toplam benzersiz ilan: {len(tum_ilanlar)} | AI analizine girecek yeni ilan: {len(yeni_aday_ilanlar)}")

    islenen = 0
    bulunan = 0

    for ilan in yeni_aday_ilanlar[:MAX_YENI_ILAN_PER_RUN]:
        try:
            metin, pdfler = ilan_icerigi_cek(session, ilan["url"])
            sonuc = ai_ile_analiz_et(ilan["baslik"], ilan["url"], metin, pdfler)
            gorulenler.add(ilan["anahtar"])
            islenen += 1

            pdf_kb = sum(len(p) for p in pdfler) // 1024
            bilgi = f"(PDF: {len(pdfler)} adet/{pdf_kb} KB, metin: {len(metin)} krk)"
            if sonuc.get("uygun") and sonuc.get("sehir_grubu") in ["ANKARA", "YAKIN_CEVRE"]:
                telegram_gonder(mesaj_formatla(sonuc, ilan["url"]))
                bulunan += 1
                print(f"[UYGUN] {bilgi} {ilan['baslik']}")
            else:
                print(f"[ELENDİ] {bilgi} {ilan['baslik']}")

            time.sleep(5)
        except Exception as e:
            print(f"[HATA] {ilan['baslik']} -> {e}")
            time.sleep(5)

    hafiza_kaydet(gorulenler)
    print(f"Tamamlandı. İncelenen: {islenen}, Telegram'a atılan: {bulunan}")


if __name__ == "__main__":
    main()