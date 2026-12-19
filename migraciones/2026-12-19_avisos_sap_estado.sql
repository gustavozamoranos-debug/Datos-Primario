-- Estado en SAP de los avisos de la web, cargado desde el Excel exportado de SAP (19-12-2026).
-- avisos_sap_estado: una fila por número de aviso con su último estado visto en una carga. Solo se guardan
-- los avisos que la web conoce (los números de avisos_sap); el resto del archivo no se sube.
-- avisos_sap_cargas: cada carga del Excel (archivo, rango de fechas, cuántos avisos coincidieron).
-- Solo el servidor (service_role) lee y escribe: RLS activo y sin políticas para anon.
-- Es aditiva: no toca avisos_sap ni otras tablas.
create table if not exists public.avisos_sap_estado (
  numero text primary key,
  status_sistema text,           -- ej. «METR ORAS», «MECE»
  status_usuario text,           -- ej. APRO, NUEV, RECH
  descripcion text,
  creado_el date,                -- «Creado el» en SAP
  prioridad text,
  clase text,                    -- M1, M4…
  ubicacion text,                -- ubicación técnica
  denominacion text,             -- denominación de la ubicación técnica
  pto_trabajo text,              -- puesto de trabajo responsable
  visto_en timestamptz not null default now(),   -- carga en que se vio por última vez
  carga_id bigint
);
alter table public.avisos_sap_estado enable row level security;

create table if not exists public.avisos_sap_cargas (
  id bigserial primary key,
  archivo text,
  filas_archivo integer,         -- avisos que traía el archivo
  desde date,                    -- «Creado el» más antiguo del archivo
  hasta date,                    -- «Creado el» más reciente
  coincidencias integer,         -- avisos del archivo que la web conoce
  cargado_en timestamptz not null default now()
);
alter table public.avisos_sap_cargas enable row level security;
