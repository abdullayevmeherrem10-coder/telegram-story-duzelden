# SMM Agent 🤖

Kiçik bizneslər üçün süni intelekt əsaslı sosial media köməkçisi.
Brendinin üslubunu öyrənir, Instagram postları (mətn + şəkil) hazırlayır və
Telegram üzərindən sənin təsdiqinə göndərir.

**Beyin:** Google Gemini (AI Studio pulsuz tier — gündə 1500 sorğu) və ya
Anthropic Claude. `.env`-də `AI_PROVIDER` ilə seçilir.

## Quraşdırma

1. **Python 3.11+** quraşdırılmış olmalıdır.

2. Asılılıqları quraşdır:
   ```
   cd smm-agent
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```

3. Açarları hazırla:
   - **Gemini (pulsuz):** [aistudio.google.com](https://aistudio.google.com) → *Get API key*
   - **Telegram bot:** Telegram-da [@BotFather](https://t.me/BotFather)-ə `/newbot` yaz → token al
   - **Öz Telegram ID-n:** [@userinfobot](https://t.me/userinfobot)-a bir mesaj yaz

4. `.env.example` faylını `.env` adı ilə kopyala və açarları doldur.

5. Brend profilini redaktə et: `data/brand_profile.json` — öz biznesinin
   məlumatlarını yaz (ton, mövzular, hashtag-lar). Bu, sistemin "beynidir".

6. `data/templates/` qovluğunda stat üçün boş sahəsi olan PNG şablonları var.
   1–10 və rusca şablonlar 1080×1080, 11–15 isə 1080×1920 ölçüsündədir.

   - `template1.png` — AZ, dırnaqlar arasında sol tərəfdə stat
   - `template2.png` — AZ, yuxarıdakı düzbucaqlı daxilində stat
   - `template3.png` — AZ, mavi-yaşıl qutuda kiçik hərflərlə stat
   - `template4.png` — AZ, tünd yaşıl ləkədə dırnaq ilə xətt arasında stat
   - `template5.png` — AZ, başın sağında ağ zolaqlar üstündə qara stat
   - `template6.png` — AZ, dırnaq altında iki üfüqi xətt arasında, 2-ci sətir qızılı
   - `template7.png` — AZ, açıq kartda dırnaq altında, "Mütəxəssis parapsixoloq"
     sözündən bir sətir yuxarıda bitir
   - `template8.png` — AZ, dırnaq altında iki xətt arasında, hər 2-ci sətir yaşıl
   - `template9.png` — AZ, aşağıdakı qara düzbucaqlıda ağ yazı
   - `template10.png` — AZ, dırnaq altındakı göy çərçivədə ağ yazı
   - `template11.png` — dəniz, yuxarıda mərkəzlənmiş tünd göy yazı
   - `template12.png` — kitab, solda qəhvəyi yazı və tünd qırmızı ikinci sətir
   - `template13.png` — ağ vərəqdə mavi əl yazısı
   - `template14.png` — dağlar, mərkəzlənmiş yazı və mavi ikinci sətir
   - `template15.png` — lavanda, solda bənövşəyi yazı
   - `template_ru1.png`, `template_ru2.png` — rusca statlar, template1/2-nin
     rusca versiyaları, gün-gün növbə ilə

   Tək postlar və gündəlik paketlər üçün AZ növbələri ayrıdır.
   Hər ikisi 1-dən 15-ə qədər gedir və 15-dən sonra yenidən 1-dən başlayır.
   Əl ilə seçim bu növbələri dəyişmir. Rusca statlar `ru1` və `ru2` arasında növbələşir.
   Şriftlər, ölçülər, rənglər və mətn sahələri `data/templates/template_config.json`
   faylında tənzimlənir. Şrift faylları `data/templates/fonts/` qovluğundadır.

7. İşə sal:
   ```
   python main.py
   ```

## İstifadə

Telegram-da botuna yaz:

| Əmr | Nə edir |
|---|---|
| `/sablon` | Əvvəlcə şablonu (1–15), sonra mövzunu seç. Mövzunu AI də seçə bilər. |
| `/yeni` | 16 mövzudan biri seçilir, sonra şablon (növbə ilə və ya 1–15) |
| `/yeni yay endirimi` | Verilən mövzuda post hazırlayır (şablon seçimi ilə) |
| `/rusca` | Rusca stat postu, şablon növbə ilə ru1 ↔ ru2 |
| `/gundelik` | Günün paketi (4 AZ + 1 RU), AZ şablonu gün-gün 1→2→…→15 |
| `/siyahi` | Son postlar və statusları |

`/start` menyusundakı **🖼 Şablonu özüm seçim** düyməsi də `/sablon` bölməsini açır.

Hər postun altında **✅ Təsdiq**, **🔄 Yenidən**, **🗑 Sil** və **➕ Əlavə yarat** düymələri var.
Təsdiqlənmiş postlar bazada saxlanılır və şəkilləri `data/output/` qovluğundadır —
hazır halda Instagram-a yükləyə bilərsən.

### Gündəlik paket yarımçıq qalmasın deyə

Paket hər gün `DAILY_POST_TIME`-da başlayır. Şəbəkə (DNS) kəsilsə və ya Gemini
503 qaytarsa / 60 saniyə cavab verməsə, bot təkrar cəhd edir və ya növbəti modelə
keçir. Yenə də çatmayan post qalsa, hər 10 dəqiqədən bir, `DAILY_CATCHUP_HOURS`
(standart 6) saat ərzində yalnız həmin postlar tamamlanır. Planın vəziyyəti bazada
saxlanılır, ona görə bot yenidən başlasa da paket qaldığı yerdən davam edir.

## Yol xəritəsi (növbəti mərhələlər)

- [ ] **Mərhələ 2:** Gündəlik avtomatik post təklifi (planlayıcı)
- [ ] **Mərhələ 3:** Instagram Graph API ilə avtomatik paylaşım
- [ ] **Mərhələ 4:** Şərhləri izləmə və cavab layihələri
- [ ] **Mərhələ 5:** Statistika və hesabatlar

## Struktur

```
smm-agent/
├── main.py              # Giriş nöqtəsi
├── smm/
│   ├── config.py        # Konfiqurasiya (.env)
│   ├── brain.py         # AI beyin (Gemini / Claude)
│   ├── imager.py        # Şablon üzərinə mətn yazan modul
│   ├── bot.py           # Telegram bot (təsdiq axını)
│   ├── net.py           # Telegram sorğularının təkrar cəhdi (şəbəkə xətası)
│   └── db.py            # SQLite verilənlər bazası
└── data/
    ├── brand_profile.json   # Brendin üslub pasportu
    ├── templates/           # Canva şablonları (PNG)
    └── output/              # Hazır post şəkilləri
```
