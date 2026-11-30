create table if not exists public.calidad_limites (
  tag text primary key,
  tipo text not null default 'analogica',      -- 'analogica' o 'digital' (digital: solo Bad y sin datos)
  rango_min double precision,                   -- valores bajo esto = fuera de rango
  rango_max double precision,                   -- tope del instrumento (saturación) / fuera de rango
  max_cambio_min double precision,              -- cambio máximo físicamente posible por minuto (vacío = no aplica)
  tol_fija double precision default 0.05,       -- variación mínima para considerar que la señal se movió
  fija_min double precision default 60,         -- minutos sin moverse (con el equipo operando) para alertar
  detectar_picos boolean default true,          -- filtro de Hampel de picos aislados
  par text,                                     -- sensor redundante para comparar
  tol_par double precision,                     -- diferencia máxima con el par
  activo boolean default true
);
alter table public.calidad_limites enable row level security;
create policy calidad_limites_select on public.calidad_limites for select to anon, authenticated using (true);
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR001:II','analogica',0,400,null,0.05,30,false,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:TIT028A','analogica',0,150,3,0.05,60,true,'S110CR01:TIT028B',5) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:TIT028B','analogica',0,150,3,0.05,60,true,'S110CR01:TIT028A',5) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:TIT015A','analogica',0,150,3,0.05,60,true,'S110CR01:TIT015B',5) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:TIT015B','analogica',0,150,3,0.05,60,true,'S110CR01:TIT015A',5) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:TIT019','analogica',0,150,3,0.05,60,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:TIT020','analogica',0,150,3,0.05,60,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:PIT017','analogica',0,500,null,0.05,60,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:PIT019','analogica',0,150,null,0.05,60,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:PIT020','analogica',0,150,null,0.05,60,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR001:DPI023','analogica',0,250,null,0.05,60,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR001:DPI024','analogica',0,250,null,0.05,60,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR001:DPI025','analogica',0,250,null,0.05,60,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR001:DPI026','analogica',0,250,null,0.05,60,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:FIT019','analogica',0,300,null,0.05,60,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:FIT020','analogica',0,300,null,0.05,60,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:VIT014A','analogica',3.8,20.5,null,0.05,60,true,'S110CR01:VIT014B',3) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:VIT014B','analogica',3.8,20.5,null,0.05,60,true,'S110CR01:VIT014A',3) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:ZIT011','analogica',-0.5,100.5,null,0.05,120,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR01:LIT029','analogica',-0.5,100.5,null,0.05,120,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('C120STOCKPILE:LIT','analogica',-0.5,100.5,null,0.05,120,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR001041:RUN','digital',null,null,null,null,null,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR001041:RUN_BBA','digital',null,null,null,null,null,true,null,null) on conflict (tag) do nothing;
insert into public.calidad_limites (tag,tipo,rango_min,rango_max,max_cambio_min,tol_fija,fija_min,detectar_picos,par,tol_par) values ('S110CR001:LAL016','digital',null,null,null,null,null,true,null,null) on conflict (tag) do nothing;

-- Ajustes 30-11-2026 (validados con Gustavo)
alter table calidad_limites add column if not exists respaldo boolean not null default false;
update calidad_limites set respaldo = true where tag in ('S110CR001:DPI023','S110CR001:DPI025');
update calidad_limites set detectar_picos = false where tag in ('S110CR01:VIT014A','S110CR01:VIT014B');
update calidad_limites set fija_min = 720 where tag = 'S110CR01:ZIT011';
