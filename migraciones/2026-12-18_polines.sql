-- Monitoreo semanal de polines (18-12-2026), copiado del reporte Power BI «Dashboard_MonitoreoPolines» (resumen por zona)
-- y de su PDF «ReportePrioridad1» (polines críticos P1). Cada semana se agrega, no se reemplaza: queda el historial.
-- Solo el servidor (service_role) lee: RLS activo y sin políticas para anon.
create table if not exists public.polines_resumen (
  anio integer not null,
  semana integer not null,
  zona text not null,
  cantidad integer not null,
  con_falla integer not null,
  agregados integer,
  normalizados integer,
  emitido date not null,
  primary key (anio, semana, zona)
);
alter table public.polines_resumen enable row level security;
create table if not exists public.polines_criticos (
  id bigserial primary key,
  anio integer not null,
  semana integer not null,
  emitido date not null,
  area text not null,
  equipo text not null,                 -- ej. 145-CV-012
  mesa text,
  estacion text not null,
  posicion text not null,               -- LD, LI, CC (central), COLLER, ESTAC (estación completa)
  criticidad text not null
);
create index if not exists idx_polines_criticos_semana on public.polines_criticos (anio, semana);
alter table public.polines_criticos enable row level security;
