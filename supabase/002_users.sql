-- 2-bosqich: foydalanuvchilar (login) qo'shilgandan keyin bir marta ishga tushiring.
-- Har bir hujjat endi uni yuklagan foydalanuvchiga tegishli bo'ladi.

alter table public.documents
  add column if not exists user_id uuid references auth.users(id) on delete cascade;

create index if not exists documents_user_idx on public.documents (user_id, created_at desc);
