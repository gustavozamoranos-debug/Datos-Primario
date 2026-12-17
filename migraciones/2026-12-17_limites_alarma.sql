-- Modo edición de límites de alarma (17-12-2026).
-- limites_alarma: límites vigentes editados desde la página (mandan sobre los del código). Vacío = sin ese nivel.
-- limites_alarma_historial: cada cambio, con el nombre escrito al entrar al modo edición, antes y después.
-- Solo el servidor (service_role) lee y escribe: RLS activo y sin políticas para anon.
create table if not exists public.limites_alarma (
  tag text primary key,
  ll double precision,
  l double precision,
  h double precision,
  hh double precision,
  editado_por text not null,
  editado_en timestamptz not null default now()
);
alter table public.limites_alarma enable row level security;

create table if not exists public.limites_alarma_historial (
  id bigserial primary key,
  tag text not null,
  antes jsonb,          -- null = la señal usaba los límites del código
  despues jsonb,        -- null = volvió a los límites del código
  editado_por text not null,
  ip text,
  creado_en timestamptz not null default now()
);
create index if not exists idx_limites_hist_tag on public.limites_alarma_historial (tag, creado_en desc);
alter table public.limites_alarma_historial enable row level security;
