-- Supabase SQL Editor'da bir marta ishga tushiring.

create extension if not exists pgcrypto;

create table if not exists public.documents (
  id             uuid primary key default gen_random_uuid(),
  user_id        uuid references auth.users(id) on delete cascade,  -- hujjat egasi
  created_at     timestamptz not null default now(),
  file_name      text not null,
  mime_type      text,
  file_size      bigint,
  storage_path   text,            -- Supabase Storage ('documents' bucket) ichidagi yo'l
  status         text not null default 'done',   -- done | error
  error          text,
  model          text,            -- tahlil qilgan Gemini modeli
  doc_type       text,            -- hujjat turi (pasport, faktura, ...)
  title          text,
  language       text,
  summary        text,            -- xulosa
  key_fields     jsonb default '[]'::jsonb,   -- [{label, value}]
  entities       jsonb default '{}'::jsonb,   -- {people, organizations, dates, amounts, locations, ids}
  tables         jsonb default '[]'::jsonb,   -- [{name, headers, rows}]
  extracted_text text,            -- to'liq OCR matn
  raw_result     jsonb            -- Gemini'ning to'liq javobi
);

create index if not exists documents_created_at_idx on public.documents (created_at desc);
create index if not exists documents_doc_type_idx   on public.documents (doc_type);
create index if not exists documents_user_idx       on public.documents (user_id, created_at desc);

-- Jadval faqat server (service_role kaliti) orqali ishlatiladi.
-- RLS yoqilgan va siyosat yo'q => anon kalit bilan hech kim o'qiy olmaydi.
alter table public.documents enable row level security;

-- Yangi loyihalarda jadvalga huquq avtomatik berilmaydi: faqat server roliga beramiz.
grant select, insert, update, delete on public.documents to service_role;
revoke all on public.documents from anon, authenticated;

-- Yuklangan asl fayllar uchun yopiq (private) bucket
insert into storage.buckets (id, name, public)
values ('documents', 'documents', false)
on conflict (id) do nothing;
