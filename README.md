# Hujjat tahlilchisi

Hujjat yoki rasm yuklanadi → asl fayl **Supabase Storage**'ga saqlanadi → **Gemini** undagi asosiy
ma'lumotlarni (tur, sarlavha, xulosa, asosiy maydonlar, shaxslar/sanalar/summalar, jadvallar, to'liq matn)
ajratib oladi → natija **Supabase** `documents` jadvaliga yoziladi. Hamma eski natijalarni ko'rish,
qidirish, JSON qilib yuklab olish va o'chirish mumkin.

Foydalanuvchilar ro'yxatdan o'tib, login qilib kiradi (Supabase Auth). Har kim faqat o'z hujjatlarini ko'radi.

Qo'llab-quvvatlanadi: JPG, PNG, WEBP, HEIC, PDF, DOCX, XLSX, TXT, CSV, MD, HTML (15 MB gacha).

## O'rnatish

1. **Supabase loyihasi** oching (https://supabase.com).
2. **SQL Editor**'da [supabase/schema.sql](supabase/schema.sql) ni ishga tushiring:
   u `documents` jadvalini va `documents` nomli yopiq storage bucket'ni yaratadi.
   (Eski bazani yangilayotgan bo'lsangiz: [supabase/002_users.sql](supabase/002_users.sql).)
3. **Project Settings → API** bo'limidan `Project URL` va `service_role` kalitini olib,
   `.env` fayliga yozing:
   ```
   SUPABASE_URL=https://xxxx.supabase.co
   SUPABASE_SERVICE_ROLE_KEY=sb_secret_...   # yoki legacy service_role (eyJ...)
   ```
4. Ishga tushiring (qo'shimcha kutubxona kerak emas, Python 3.9+):
   ```
   python3 server.py
   ```
5. Brauzerda oching: http://localhost:8000

## Sozlamalar (`.env`)

| O'zgaruvchi | Ma'nosi |
|---|---|
| `GEMINI_API_KEY` | Google AI (Gemini) kaliti |
| `GEMINI_MODEL` | Asosiy model (standart: `gemini-3.5-flash-lite`) |
| `GEMINI_TIMEOUT` | Bitta model uchun kutish vaqti, soniya (standart: 120) |
| `GEMINI_FALLBACK_MODELS` | Asosiy model band bo'lsa ishlatiladigan modellar, vergul bilan |
| `OUTPUT_LANGUAGE` | Xulosa va maydon nomlari tili (standart: o'zbek) |
| `MAX_FILE_MB` | Maksimal fayl hajmi |
| `PORT` | Server porti |

## Xavfsizlik

- Gemini va Supabase kalitlari faqat serverda (`.env`) turadi, brauzerga yuborilmaydi.
- `service_role` kaliti RLS'ni chetlab o'tadi — uni hech qachon frontend kodiga yoki gitga qo'ymang.
- Login: parol Supabase Auth'da saqlanadi; brauzerga faqat HttpOnly cookie beriladi. Sessiya 30 kun, avtomatik yangilanadi.
- Har bir so'rov foydalanuvchi ID si bo'yicha filtrlanadi, fayllar `user_id/...` papkasida saqlanadi.
- Boshqa saytdan kelgan POST/DELETE so'rovlari rad etiladi (Origin tekshiruvi + SameSite cookie).
- Server faqat `127.0.0.1` da tinglaydi. Internetga chiqarishda HTTPS va ro'yxatdan o'tishga cheklov qo'shing.

## API

| Metod | Yo'l | Vazifasi |
|---|---|---|
| `POST` | `/api/auth/signup` | `{name, email, password}` — ro'yxatdan o'tish |
| `POST` | `/api/auth/login` | `{email, password}` — kirish |
| `POST` | `/api/auth/logout` | Chiqish |
| `GET` | `/api/auth/me` | Joriy foydalanuvchi |
| `POST` | `/api/documents` | `{fileName, mimeType, data(base64)}` — yuklash va tahlil |
| `GET` | `/api/documents?q=` | Ro'yxat / qidiruv |
| `GET` | `/api/documents/{id}` | To'liq natija |
| `GET` | `/api/documents/{id}/file` | Asl faylga vaqtinchalik (1 soat) havola |
| `DELETE` | `/api/documents/{id}` | Yozuv va faylni o'chirish |
| `GET` | `/api/stats` | Umumiy statistika |
