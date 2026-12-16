# Stock Control

Documentación general del sistema de reparto de leads (Stock Control) de NeuronUP: qué hace, cómo funciona por dentro a nivel lógico, dónde se guarda cada dato y cómo se usa el dashboard.

No es documentación de código línea a línea: explica los flujos y las reglas que sigue el sistema.

---

## Índice

1. [Qué es y para qué sirve](#1-qué-es-y-para-qué-sirve)
2. [Piezas del sistema](#2-piezas-del-sistema)
3. [Qué hace el sistema solo (tareas programadas)](#3-qué-hace-el-sistema-solo-tareas-programadas)
4. [Sincronización con HubSpot](#4-sincronización-con-hubspot)
5. [En qué situación puede estar un lead](#5-en-qué-situación-puede-estar-un-lead)
6. [La distribución, paso a paso](#6-la-distribución-paso-a-paso)
7. [Reconcile: leads borrados en HubSpot](#7-reconcile-leads-borrados-en-hubspot)
8. [Usuarios: alta, edición, activación y baja](#8-usuarios-alta-edición-activación-y-baja)
9. [Dónde se guarda cada dato (base de datos)](#9-dónde-se-guarda-cada-dato-base-de-datos)
10. [Guía de uso del dashboard](#10-guía-de-uso-del-dashboard)
11. [Operación y mantenimiento](#11-operación-y-mantenimiento)
12. [Limitaciones y pendientes](#12-limitaciones-y-pendientes)
13. [Glosario](#13-glosario)

---

## 1. Qué es y para qué sirve

Los leads de NeuronUP viven en HubSpot. Stock Control se encarga de **repartirlos automáticamente entre los SDR/BDR/AE** para que cada uno tenga siempre una cartera ("stock") de leads con la que trabajar, sin que nadie tenga que asignarlos a mano.

En pocas palabras:

- Cada usuario tiene un **stock máximo** (p. ej. 10 leads) y un **umbral de recarga** (p. ej. 3).
- Cuando sus leads en curso bajan hasta el umbral, el sistema le **rellena el stock hasta el máximo** con los mejores leads disponibles (por score) de sus mercados y pipelines.
- La asignación se hace **en HubSpot** (propiedad `sdr_who_manages`) y en la copia local.
- El **dashboard** permite ver el estado de todo (pool, asignados, carga de cada usuario, historial de repartos) y configurar usuarios, mercados y automatización.

---

## 2. Piezas del sistema

```
                 ┌──────────────────────────┐
                 │         HubSpot          │  ← fuente de verdad de los leads
                 └──────────┬───────────────┘
           lee (sync, reconcile) │ ▲ escribe el owner (distribución)
                                 ▼ │
┌───────────────────────────────────────────────┐      ┌─────────────────────┐
│ Backend Flask  (repo flask-server)            │◄────►│ PostgreSQL          │
│ · API para el dashboard                       │      │ stock_control_db    │
│ · Tareas programadas: sync, distribución,     │      │ (copia local de     │
│   reconcile                                   │      │  leads + config)    │
└──────────────────────┬────────────────────────┘      └─────────────────────┘
                       │ API REST (JSON)
                       ▼
┌───────────────────────────────────────────────┐
│ Dashboard (repo nup-app-ops/dashboard)        │
│ · /stock-control        → pantalla principal  │
│ · /stock-control/users  → gestión de usuarios │
└───────────────────────────────────────────────┘
```

| Pieza | Dónde está | Qué hace |
|---|---|---|
| **HubSpot** | — | Donde están los leads de verdad. El objeto usado es **Leads** (no Contacts ni Deals). |
| **Backend Flask** | `flask-server` (contenedor `stock-control-server-michael`) | Sincroniza leads, decide el reparto, lo ejecuta en HubSpot y sirve los datos al dashboard. |
| **Base de datos** | PostgreSQL (`postgres-michael`, BD `stock_control_db`) | Copia local de los leads y toda la configuración (usuarios, mercados, objetivos, historial). |
| **Dashboard** | `nup-app-ops/dashboard` (Next.js), rutas `/stock-control` | Interfaz para ver y configurar todo. No tiene lógica de negocio propia: todo lo calcula el backend. |

**¿Por qué una copia local de los leads?** Para poder calcular en segundos el stock de cada usuario, el pool, las métricas y el reparto sin consultar HubSpot lead a lead. HubSpot solo se consulta lead a lead justo antes de asignar (para no asignar con datos viejos) y en las tareas de sincronización.

---

## 3. Qué hace el sistema solo (tareas programadas)

El backend ejecuta tres tareas automáticas (hora de Madrid):

| Cuándo | Tarea | Para qué |
|---|---|---|
| Cada hora en punto (**:00**) | **Sync** | Trae de HubSpot los leads creados o modificados desde la última vez. |
| Cada hora, a y media (**:30**) | **Distribución** | Rellena el stock de los usuarios que lo necesitan. |
| Cada día a las **06:15** | **Reconcile** | Detecta leads que se borraron en HubSpot y los saca de los conteos. |

El orden sync (:00) → distribución (:30) es intencionado: la distribución trabaja con datos sincronizados hace media hora como mucho.

Las tres solo se ejecutan dentro del servidor web. Si se lanza un script a mano (ver [Operación](#11-operación-y-mantenimiento)), ese script **no** arranca un segundo programador de tareas.

---

## 4. Sincronización con HubSpot

### Qué se trae

En cada sync se piden a HubSpot los leads cuya fecha de última modificación es posterior a la del último sync correcto. Por cada lead se guarda localmente:

- nombre, pipeline y etapa (stage),
- **mercado** (a partir de la propiedad `market_hubspot`),
- **owner**: la propiedad `sdr_who_manages` (el SDR que lo gestiona),
- origen (inbound/outbound), fuentes, vertical (`vertical_negocio_lead`), segmento (`segmento`), score (`lead_priority_score`) y fecha de creación.

### Reglas importantes

- **Pipelines ignorados**: *Leads Academy* y *Lead pipeline* no se importan. Si un lead que ya teníamos se mueve a uno de esos pipelines, se **borra de la copia local** (deja de contar en todo).
- **Mercados**: el código de HubSpot se traduce a nuestros 6 mercados: `ES` → España, `BR`/`PT`/`BRPT` → Brasil - Portugal, `FR` → Francia, `MX`/`LATAM` → LATAM, `IT` → Italia, `US` → USA. Un código desconocido o vacío deja el lead **sin mercado**.
- **Owner**: el valor de `sdr_who_manages` es el **ID de owner de HubSpot**. Si coincide con un usuario del dashboard, el lead se le asigna a ese usuario. Si no coincide con ninguno, el lead queda con **owner externo** (lo gestiona alguien que no está en el dashboard, p. ej. otro equipo).
- **Ventana de solape**: cada sync vuelve a mirar también los 10 minutos anteriores al último sync. HubSpot tarda a veces en indexar los cambios y así no se pierde ninguno. Volver a procesar un lead no tiene efecto negativo.
- **Si el sync falla** a medias (error de HubSpot), no se avanza la fecha de último sync: la siguiente ejecución vuelve a intentarlo desde el mismo punto.
- **Re-vinculación**: al final de cada sync, cualquier lead cuyo owner de HubSpot corresponda a un usuario del dashboard queda vinculado a él (útil cuando se da de alta un usuario que ya tenía leads en HubSpot).

---

## 5. En qué situación puede estar un lead

Esta clasificación es la base de todas las métricas y del reparto.

### Lead vivo (en curso)

Un lead está **vivo** si:

- su etapa **no** es Qualified, Disqualified ni *Deleted* (borrado en HubSpot, ver [Reconcile](#7-reconcile-leads-borrados-en-hubspot)), y
- su pipeline **no** es Leads Academy.

Es decir: New, Attempting, Conversation, Hot… Los leads vivos son los que **cuentan en el stock** de un usuario.

### Los cuatro grupos de leads vivos

Todo lead vivo está exactamente en uno de estos grupos:

| Grupo | Condición |
|---|---|
| **En pool** | Sin owner y con todos los datos necesarios para repartirse: mercado, score, segmento y vertical *NeuronUP*. |
| **Asignado** | Su owner es un usuario del dashboard. |
| **Fuera del pool** | Sin owner, pero le falta algún dato (sin mercado, sin score, sin segmento o vertical distinta de NeuronUP). No se puede repartir hasta que se complete en HubSpot. |
| **Owner externo** | Tiene owner en HubSpot, pero ese owner no es usuario del dashboard. |

Siempre se cumple: **Vivos = En pool + Asignados + Fuera del pool + Owner externo.**

### Lead cerrado

Qualified o Disqualified. No cuenta en el stock de nadie, pero sí en las métricas de calificación.

---

## 6. La distribución, paso a paso

Se ejecuta cada hora a las :30 (y también se puede lanzar a mano). Cada ejecución queda registrada en el **historial** (ver más abajo).

### 6.1 Interruptores previos

Antes de nada se comprueba la automatización a tres niveles. Para que un usuario reciba leads tienen que estar activos los tres:

1. **Automatización global** (botón "Automatización: ON/OFF" del dashboard). Si está apagada, no se reparte nada.
2. **Automatización del mercado** (los botones con bandera). Un mercado apagado no recibe leads.
3. **Automatización del usuario** (el botón giratorio de cada usuario). Un usuario apagado (*inactivo*) no recibe leads.

### 6.2 Qué usuarios necesitan recarga

Un usuario entra en el reparto si:

- está activo y tiene al menos un mercado activo asignado, y
- su **stock actual** (leads vivos asignados) es **igual o menor que su umbral de recarga**.

Cuando entra, se le rellena **hasta su stock máximo**, no solo hasta el umbral. Ejemplo: máximo 10, umbral 3, stock actual 2 → se le asignan hasta 8 leads.

También necesita tener al menos un pipeline permitido (Mid-Market y/o Enterprise); si no, se salta.

### 6.3 Candidatos

Se toman todos los leads **en pool** (ver sección 5), ordenados de **mayor a menor score**. Siempre se intenta dar primero los mejores leads.

### 6.4 Reparto por mercado

Si un usuario trabaja varios mercados, su stock máximo se reparte entre ellos:

- **Equitativo** (por defecto): a partes iguales. Ejemplo: máximo 10 con España y LATAM → 5 y 5.
- **Personalizado**: según los porcentajes configurados en su ficha (deben sumar 100 %). Ejemplo: España 80 % / Brasil 20 % con máximo 10 → 8 y 2.

Con eso se calcula, por mercado, cuántos leads le faltan: **objetivo del mercado − leads vivos que ya tiene en ese mercado**. Esos son sus **huecos** en cada mercado. (La métrica "Huecos" del dashboard es la suma de estos huecos de todos los usuarios activos de cada mercado.)

### 6.5 Reparto Enterprise / Mid-Market

Cada usuario puede tener un **objetivo Enterprise** (p. ej. 60 % ENT / 40 % MM):

- **Con objetivo**: los huecos de cada mercado se dividen según ese porcentaje y el sistema va alternando para acercarse a él (si va corto de ENT da ENT; si va corto de MM da MM).
- **Sin objetivo**: no hay restricción; se da lo que haya, empezando por Enterprise.

Solo se dan leads de los pipelines que el usuario tiene permitidos.

### 6.6 Orden del reparto

Para cada usuario que necesita recarga:

1. **Ronda por mercados**: se recorren sus mercados empezando por el que más huecos tiene, y en cada vuelta se le da **un lead por mercado**: el mejor (por score) del tipo que toque (ENT o MM). Así un mercado no se lleva todo antes que los demás. Si en un mercado no hay leads del tipo que toca, solo se da el otro tipo si su cupo aún no está cubierto; si no, ese mercado se queda sin rellenar en esta fase.
2. **Relleno**: si después de las rondas todavía le quedan huecos (porque algún mercado no tenía leads), se rellenan con los mejores leads de **cualquiera de sus mercados**, respetando solo el objetivo ENT/MM global.

Los usuarios se procesan uno detrás de otro; un lead dado a un usuario ya no está disponible para el siguiente.

### 6.7 Comprobación en HubSpot antes de asignar

Antes de asignar cada lead, se consulta **ese lead en HubSpot en ese momento** (la copia local puede tener hasta una hora de antigüedad) y se actualiza la copia local con lo que diga HubSpot. Entonces:

| Lo que encuentra en HubSpot | Qué hace |
|---|---|
| El lead ya es de **este mismo usuario** | No hace nada en HubSpot; recalcula lo que le falta al usuario y sigue. |
| El lead ya tiene **otro owner** (alguien lo asignó mientras tanto) | Guarda el cambio y **reinicia toda la distribución** con los datos actualizados (como máximo 5 reinicios por ejecución; si se alcanzan, sigue en la siguiente hora). |
| La etapa ya es Qualified/Disqualified, el pipeline es Academy o no es un pipeline permitido para el usuario | Descarta el lead y sigue con el siguiente. |
| Todo correcto | **Escribe el owner en HubSpot** (`sdr_who_manages`) y, si HubSpot lo confirma, lo asigna en la copia local. |

Si HubSpot no responde (error o tiempo de espera agotado) con un lead concreto, ese lead se salta y la distribución continúa con los demás.

### 6.8 Historial

Cada ejecución guarda:

- cuándo empezó y terminó,
- cómo se lanzó: **automática** (tarea de las :30), **manual** (desde la API) o **script** (desde terminal),
- resultado: correcta o con error (y el mensaje de error),
- cuántos leads asignó y cuántos reinicios hubo,
- si no asignó nada, el motivo: *"Ningún SDR necesita restock"*, *"No hay leads en el pool para asignar"* o *"Automatización global desactivada"*,
- **cada lead asignado**: a quién, de qué mercado, pipeline y score.

Se consulta en el dashboard con el botón **Historial**.

---

## 7. Reconcile: leads borrados en HubSpot

El sync solo trae leads **modificados**; un lead **borrado** en HubSpot no aparece nunca en el sync y se quedaría en la copia local para siempre, contando en el stock de alguien.

Por eso, cada día a las 06:15:

1. Se toman todos los leads vivos de la copia local.
2. Se consultan en HubSpot en bloques de 100.
3. Los que HubSpot ya no tiene (borrados o archivados) pasan a etapa **Deleted**. Conservan el owner para saber de quién eran, pero dejan de contar en cualquier métrica y en el stock.

Medidas de seguridad:

- Si HubSpot devuelve un error, o un bloque entero vuelve vacío (señal de un problema de acceso, no de 100 leads borrados), **no se marca nada**.
- Si un lead se restaura en HubSpot desde la papelera, el siguiente sync lo vuelve a traer con su etapa real.

---

## 8. Usuarios: alta, edición, activación y baja

### Identidad del usuario

Cada usuario del dashboard corresponde a un **owner de HubSpot**, identificado por su **ID de owner** (el mismo valor que se escribe en `sdr_who_manages`). Sin ese ID no puede recibir leads, por eso **no se puede crear un usuario sin un ID de HubSpot válido**.

### Alta

Desde la pantalla de usuarios → **Altas y bajas** → **Crear**:

- Se elige la persona de una lista de **owners activos de HubSpot** que aún no son usuarios (no se puede escribir un ID a mano).
- El servidor vuelve a comprobar con HubSpot que ese ID existe y está activo antes de crearlo. Si HubSpot no lo confirma, no se crea.
- Nombre y email se toman de HubSpot.
- Hay que indicar rol, mercados, pipelines, stock máximo y umbral (y opcionalmente objetivo ENT y reparto por mercado).
- **El usuario se crea desactivado**: no recibe leads hasta que se active.

### Edición

Desde el botón de editar de cada tarjeta se puede cambiar: mercados y su reparto (equitativo o porcentajes), rol, stock máximo, umbral de recarga, pipelines permitidos y objetivo Enterprise. Los cambios se aplican en la siguiente distribución.

### Activar / desactivar

El botón giratorio de cada usuario activa o desactiva su automatización.

- **Activo**: recibe leads cuando su stock baja al umbral.
- **Inactivo**: no recibe leads nuevos, pero **conserva los que ya tiene** y sigue apareciendo en el dashboard (separado de los activos), porque puede seguir teniendo leads en curso.

### Baja (eliminar)

Desde **Altas y bajas** → **Eliminar**:

- Solo pueden eliminar **Michael Ezeh** y **Lucas Jimenez** (se indica quién elimina; el servidor rechaza cualquier otro nombre).
- **No se puede eliminar a un usuario con leads vivos**: primero hay que vaciar su stock.
- Hay dos pantallas de confirmación.
- Sus leads cerrados (Qualified/Disqualified) se desvinculan del usuario, pero conservan el owner de HubSpot.
- Cada baja queda registrada: a quién, su ID de HubSpot, quién la hizo y cuándo.
- La baja **no toca HubSpot**: la persona sigue existiendo allí como owner.

---

## 9. Dónde se guarda cada dato (base de datos)

Base de datos PostgreSQL `stock_control_db`. Todas las fechas se guardan en **hora UTC**; el dashboard las muestra en hora local.

| Tabla | Qué guarda |
|---|---|
| `leads` | **Copia local de los leads de HubSpot**: ID de HubSpot, nombre, mercado, pipeline, etapa, origen, fuentes, vertical, segmento, score, fecha de creación, **owner local** (`user_id`, el usuario del dashboard) y **owner de HubSpot** (`raw_owner`, el ID tal cual viene de HubSpot, sea o no usuario del dashboard). Los leads borrados en HubSpot se quedan con etapa `Deleted`. |
| `users` | **Usuarios del dashboard**: nombre, email, ID de owner de HubSpot, rol, stock máximo, umbral de recarga, pipelines permitidos, objetivo Enterprise y si su automatización está activa. |
| `user_markets` | Qué **mercados** tiene asignados cada usuario (uno o varios). |
| `user_market_targets` | **Reparto personalizado por mercado** de cada usuario (porcentajes). Si un usuario no tiene filas aquí, su reparto es equitativo. |
| `markets` | Los **6 mercados** (España, Brasil - Portugal, Francia, LATAM, Italia, USA) y si su automatización está activa. |
| `global_settings` | Una sola fila con la configuración general: **automatización global**, **fecha del último cambio sincronizado** desde HubSpot (desde dónde empieza el siguiente sync) y preferencias de rotación automática de las tarjetas del dashboard. |
| `distribution_runs` | **Historial**: una fila por ejecución de la distribución (inicio, fin, cómo se lanzó, resultado, total asignado, reinicios, motivo o error). |
| `distribution_assignments` | **Historial**: una fila por lead asignado en cada ejecución (lead, usuario, mercado, pipeline, score, hora). Nombres guardados tal como eran en ese momento. |
| `user_deletions` | **Registro de bajas**: usuario eliminado, su ID de HubSpot, quién lo eliminó, cuántos leads cerrados se desvincularon y cuándo. |
| `lead_history` | Prevista para guardar cambios de etapa; actualmente **no se usa**. |

Las tablas se crean solas al arrancar el backend si no existen. **No** se modifican solas: si en el futuro se añade una columna a una tabla existente, hay que aplicarla a mano en la base de datos.

---

## 10. Guía de uso del dashboard

### 10.1 Pantalla principal (`/stock-control`)

Pensada para verse entera sin hacer scroll.

**Cabecera**

- **Último cambio de HubSpot: hace X min**: momento del último cambio que trajo el sync (pasando el ratón se ve la fecha exacta). De noche puede marcar varias horas aunque el sync funcione: simplemente nadie ha cambiado nada.
- **Automatización: ON/OFF**: interruptor global. Al apagarlo pide confirmación, porque detiene el reparto en todos los mercados.
- **Botones con bandera**: automatización de cada mercado (verde = activo, rojo = apagado). Con la global apagada, no se pueden tocar.
- **Historial**: abre el historial de distribuciones.
- **Usuarios**: va a la gestión de usuarios.
- **Recargar**: vuelve a pedir los datos al servidor.

**Fila de métricas** (cada una tiene un icono ⓘ; al pasar el ratón explica qué es y da el detalle):

| Métrica | Qué muestra |
|---|---|
| Vivos | Leads en curso. El detalle muestra su desglose: en pool + asignados + fuera del pool + owner externo. |
| En pool | Leads listos para repartir (y % sobre los vivos). |
| Asignados | Leads vivos con un usuario del dashboard (y % sobre los vivos). |
| Score pool | Score medio de los leads del pool. El detalle muestra los vivos por tramos de score. |
| In / Out | % y número de leads vivos inbound y outbound. |
| MM / ENT | Leads vivos por pipeline y ratio MM por cada ENT. |
| Fuera del pool | Leads sin owner que no pueden repartirse y el motivo (sin mercado, sin score, sin segmento, vertical no NeuronUP), más los leads con owner externo y de quién son. Si hay alguno, sale en naranja: conviene revisarlos en HubSpot. |
| En curso | Leads vivos por etapa: New, Attempting, Contacted. |
| Calificados | De los leads ya cerrados, % que acabaron Qualified (barra verde) frente a Disqualified (roja). |

**Pool por mercado / Asignados por mercado**

Dos tarjetas con el mismo formato. Las flechas laterales cambian entre 4 vistas: **tabla**, **barras MM/ENT**, **barras inbound/outbound** y **gráfico circular**. El botón giratorio de la esquina activa la **rotación automática** entre vistas cada 10 segundos (se guarda para todos).

La tabla del pool incluye la columna **Huecos**: cuántos leads podrían absorber ahora mismo los usuarios activos de ese mercado. En rojo si hay **menos leads en el pool que huecos** (falta pool en ese mercado).

**Carga por SDR**

Una columna por mercado (y "Sin mercado" si hay usuarios sin mercado):

- Primero los **activos**, ordenados de más a menos cargados. El fondo de cada fila se rellena según su carga: **verde** normal, **ámbar** por encima del 80 %, **rojo** si supera su máximo.
- Debajo, plegados, los **Inactivos (N)**; se despliegan con un clic.
- "+1" junto a un nombre indica que ese usuario también está en otro mercado (aparece en ambas columnas).
- El botón giratorio de cada fila activa o desactiva a ese usuario.

**Historial de distribuciones**

- A la izquierda, las últimas ejecuciones (fecha, cómo se lanzó y leads asignados; "Error" si falló). Por defecto se ocultan las que no asignaron nada; se muestran marcando **"Incluir ejecuciones sin leads"**.
- A la derecha, el detalle de la seleccionada: total, fecha, motivo o error, **cuántos leads recibió cada usuario** (por mercado y MM/ENT) y la lista completa de leads en **"Ver los N leads"**.

### 10.2 Gestión de usuarios (`/stock-control/users`)

**Cabecera**: totales de usuarios activos/inactivos, origen (in/out), pipeline (ENT/MM), % de vivos por mercado y la barra asignados vs pool. Botones: **Altas y bajas**, volver al dashboard, recargar.

**Tarjetas de usuario**, agrupadas por mercado (activos arriba, inactivos debajo en gris):

- Nombre, rol y botones de **editar** y **activar/desactivar**.
- Barra de stock con el número de leads / máximo (mismos colores que en la pantalla principal).
- **IN / OUT / MM / ENT** de su stock actual. Bajo ENT se ve su **objetivo** ("obj. 60 %" o "obj. —" si no tiene). Pasando el ratón por cada valor se ve el detalle.

**Editar un usuario** (botón de lápiz):

- **Mercados y reparto**: marcar mercados; con **Equitativo** el stock se reparte por igual, con **Personalizado** se indica el % de cada mercado (deben sumar 100 %). Junto a cada mercado se ve cuántos leads tiene ahora en él.
- **Rol y capacidad**: rol, stock máximo y umbral de recarga.
- **Pipelines**: Mid-Market y/o Enterprise (relleno = permitido).
- **Objetivo Enterprise**: desmarcar "Sin objetivo" y ajustar el % con la barra.
- Los errores (p. ej. porcentajes que no suman 100) aparecen abajo junto a los botones.

**Altas y bajas**

- **Crear**: elegir la persona de HubSpot (buscador por nombre, email o ID), configurar y **Crear**. Se crea desactivada.
- **Eliminar**: elegir el usuario (los que tienen leads vivos aparecen en gris y no se pueden elegir) → primera confirmación con el resumen → indicar quién eres → **Eliminar definitivamente**.

---

## 11. Operación y mantenimiento

### Despliegue

- **Backend**: contenedor `stock-control-server-michael` (gunicorn). Variables necesarias: `DATABASE_URL` (en el `.env` del servidor), `HUBSPOT_TOKEN`, `PYTHONUNBUFFERED=1` (para que los logs salgan al momento).
- **Gunicorn debe ejecutarse con 1 solo worker**: cada worker arranca sus propias tareas programadas; con varios, el sync y la distribución se ejecutarían varias veces.
- **Dashboard**: la URL del backend se configura con `NEXT_PUBLIC_STOCK_CONTROL_URL`.
- Cuando un cambio afecta a backend y dashboard a la vez, desplegar **los dos juntos**.
- Al arrancar, el backend crea las tablas que falten (no hace falta SQL para tablas nuevas).

### Comprobar que todo funciona

```bash
# Arranque: debe aparecer "Scheduler iniciado: sync cada hora (:00) + distribución cada hora (:30) + reconcile diario 06:15"
sudo docker logs --tail 50 stock-control-server-michael

# Resultado de los últimos sync y repartos
sudo docker logs --since 2h stock-control-server-michael 2>&1 | grep -E "Sync completado|Distribución|asignado|ERROR"
```

### Lanzar tareas a mano

Dentro del contenedor (`sudo docker exec -it stock-control-server-michael <comando>`):

| Comando | Qué hace |
|---|---|
| `python sync_incremental.py` | Sync con HubSpot ahora mismo. |
| `python automation.py` | Distribución ahora mismo (queda en el historial como "script"). |
| `python reconcile.py --dry-run` | Muestra qué leads se marcarían como borrados, **sin cambiar nada**. |
| `python reconcile.py` | Reconcile real. |

También se puede lanzar la distribución con `POST /api/distribute` (queda como "manual").

### Consultas útiles (psql)

Acceso: `sudo docker exec -it postgres-michael psql -U michael -d stock_control_db`

```sql
-- Stock de un usuario por etapa (cambiar el ID de HubSpot)
SELECT l.pipeline, l.stage, count(*)
FROM leads l JOIN users u ON u.id = l.user_id
WHERE u.hubspot_user_id = '35767020'
  AND l.stage NOT ILIKE '%Qualified%' AND l.stage <> 'Deleted'
GROUP BY 1, 2 ORDER BY 3 DESC;

-- Leads marcados como borrados en HubSpot
SELECT count(*) FROM leads WHERE stage = 'Deleted';

-- Últimas distribuciones
SELECT id, started_at, trigger, status, total_assigned, note, error
FROM distribution_runs ORDER BY started_at DESC LIMIT 20;

-- Quién eliminó a quién
SELECT user_name, hubspot_user_id, deleted_by, unlinked_leads, deleted_at
FROM user_deletions ORDER BY deleted_at DESC;
```

### Otros archivos del backend

| Archivo | Uso |
|---|---|
| `seed.py` | Crea los 6 mercados en una base de datos nueva. |
| `seed_bdrs.py` | Lista histórica de usuarios iniciales. **No volver a ejecutarlo**: crea a todos los de su lista que no existan, incluidos los que se hayan eliminado desde el dashboard. Los usuarios se gestionan ahora desde el dashboard. |
| `create_test_leads.py`, `import_test_leads.py` | Solo para pruebas (leads TEST en HubSpot). |
| `comando.md` | Notas de comandos de prueba. |

---

## 12. Limitaciones y pendientes

- **La API no tiene autenticación**: cualquiera que conozca la URL del backend puede llamar a sus endpoints (cambiar automatización, lanzar repartos, editar usuarios). Además, quién elimina un usuario se indica eligiendo un nombre, no se verifica. Recomendado: protegerla (clave de API o acceso solo desde la red interna).
- **Leads Academy** no se gestionan: se ignoran en el sync. Está previsto incorporarlos como un pipeline más, para el equipo de Academy (que es independiente de los SDR de Mid-Market/Enterprise).
- **Mercados fijos en el código**: añadir un mercado nuevo requiere cambios en backend (traducción de códigos de HubSpot, códigos de bandera) y dashboard (lista de mercados).
- **El historial empieza con el despliegue** que lo introdujo: no hay registro de repartos anteriores.
- **"Último cambio de HubSpot"** indica el último cambio importado, no la hora en que se ejecutó el sync.
- **Orden de los usuarios en el reparto**: se procesan en el orden de la base de datos, sin prioridad. Si el pool es escaso, los primeros pueden llevarse más.
- **Rendimiento**: las pantallas del dashboard hacen bastantes consultas a la base de datos por petición. Con el volumen actual va bien; si crece mucho, se puede optimizar.
- **Cambios de estructura en tablas existentes** se aplican a mano (no hay herramienta de migraciones).
- **Owners archivados en HubSpot**: si alguien se desactiva en HubSpot, sigue siendo usuario del dashboard hasta que se elimine aquí. Conviene revisarlo de vez en cuando.

---

## 13. Glosario

| Término | Significado |
|---|---|
| **Lead vivo / en curso** | Lead que no está Qualified, Disqualified ni Deleted y no es de Academy. |
| **Stock** | Leads vivos asignados a un usuario. |
| **Stock máximo** | Tope de leads vivos de un usuario. La recarga rellena hasta aquí. |
| **Umbral de recarga** | Cuando el stock baja hasta este número (o menos), el usuario entra en el reparto. |
| **Pool** | Leads vivos sin owner y con todos los datos para repartirse. |
| **Fuera del pool** | Leads vivos sin owner a los que les falta mercado, score, segmento o vertical NeuronUP. |
| **Owner externo** | Lead con owner en HubSpot que no es usuario del dashboard. |
| **Huecos** | Leads que le faltan a un usuario para llegar a su objetivo en un mercado. En el dashboard, la suma de los usuarios activos de cada mercado. |
| **Objetivo Enterprise** | % del stock que debería ser Enterprise (el resto, Mid-Market). Opcional. |
| **Reparto por mercado** | Cómo se divide el stock máximo entre los mercados de un usuario: equitativo o por porcentajes. |
| **Activo / Inactivo** | Usuario con la automatización encendida (recibe leads) o apagada (no recibe, pero conserva los suyos). |
| **Sync** | Copia de los cambios de HubSpot a la base de datos local (cada hora). |
| **Distribución / Reparto** | Asignación automática de leads del pool a los usuarios que lo necesitan (cada hora). |
| **Reconcile** | Revisión diaria que marca como Deleted los leads borrados en HubSpot. |
| **Deleted** | Etapa que damos a un lead que ya no existe en HubSpot. No cuenta en nada. |
| **sdr_who_manages** | Propiedad de HubSpot donde se guarda el owner del lead (ID de owner de HubSpot). |
| **MM / ENT** | Pipelines Mid-Market Leads / Enterprise Leads. |
