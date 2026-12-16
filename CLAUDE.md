# Stock Control (backend Flask)

Documentación completa del proyecto: [STOCK_CONTROL.md](STOCK_CONTROL.md).

## Mantener ops-brain al día
La parte de negocio y arquitectura de este proyecto también vive en ops-brain
(`/home/michael/ops_brain_michael`, carpeta `sistemas/stock-control/`, responsable: michael).
La información fluye en una sola dirección: **este proyecto → ops-brain**, nunca al revés.

**Cuándo:** si un cambio altera reglas de negocio, comportamiento o arquitectura (reparto, estados
de lead, sincronización, mercados, usuarios, tablas, pantallas, tareas programadas, limitaciones),
actualiza primero `STOCK_CONTROL.md` y después el archivo correspondiente de ops-brain:

| Sección de STOCK_CONTROL.md | Archivo en ops-brain (`sistemas/stock-control/`) |
|---|---|
| 1, 2, 3, 12, 13 (qué es, piezas, tareas, limitaciones, glosario) | `README.md` |
| 4 y 7 (sincronización, reconcile) | `sincronizacion.md` |
| 5 y 6 (estados de un lead, distribución) | `reparto.md` |
| 8 (usuarios) | `usuarios.md` |
| 9 (base de datos) | `datos.md` |
| 10 (guía del dashboard) | `panel.md` |
| 11 (operación y mantenimiento) | **No va a ops-brain** |

**Cómo:** sigue las reglas de ops-brain (`AGENTS.md` de ese repo):
- **Nunca** copies a ops-brain secretos, credenciales, tokens, IPs, dominios, puertos, rutas del
  servidor, variables de entorno, comandos de despliegue ni detalles de seguridad.
- Actualiza `actualizado` con la fecha de hoy en cada archivo que toques. No rellenes
  `validado_por` ni `validado_en`.
- En ops-brain, ejecuta `python3 scripts/validar.py` y `python3 scripts/generar_mapas.py` y corrige
  los errores.
- Haz `git pull --rebase` y un commit pequeño en `main` con mensaje `sistemas: qué cambia`.
- **No hagas `git push` en ops-brain sin preguntarle antes a Michael.**
