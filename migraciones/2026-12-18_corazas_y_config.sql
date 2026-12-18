-- Desgaste de corazas, reglas de alarma, ajustes y filas de las tablas (18-12-2026).
-- corazas_lecturas: una fila por chancador y lectura, copiada del reporte Power BI «Analisis_Altura_Taza».
-- config_pagina: lo que se edita con clave desde la página. tipo: regla | parametro | tabla.
-- config_pagina_historial: cada cambio, con quién, antes y después.
-- Solo el servidor (service_role) lee y escribe: RLS activo y sin políticas para anon.
create table if not exists public.corazas_lecturas (
  equipo text not null,                 -- ej. 145-CR-011
  fecha_lectura date not null,
  inicio_ciclo date not null,
  dias_ciclo integer not null,
  remanente_mm double precision not null,
  ton_por_mm double precision,
  cambio_proyectado date,
  proveedor text,
  creado_en timestamptz not null default now(),
  primary key (equipo, fecha_lectura)
);
alter table public.corazas_lecturas enable row level security;

create table if not exists public.config_pagina (
  tipo text not null,
  clave text not null,
  datos jsonb not null,
  editado_por text not null,
  editado_en timestamptz not null default now(),
  primary key (tipo, clave)
);
alter table public.config_pagina enable row level security;

create table if not exists public.config_pagina_historial (
  id bigserial primary key,
  tipo text not null,
  clave text not null,
  antes jsonb,
  despues jsonb,
  editado_por text not null,
  ip text,
  creado_en timestamptz not null default now()
);
create index if not exists idx_config_hist on public.config_pagina_historial (tipo, clave, creado_en desc);
alter table public.config_pagina_historial enable row level security;
