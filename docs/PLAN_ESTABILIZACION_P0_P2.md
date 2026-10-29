# Plan de estabilización P0–P2

Este plan prioriza coherencia de datos y comportamiento antes de refactorizar módulos. Se autoriza una única reinicialización destructiva de la BBDD actual para esta transición, siempre que se confirme y documente que es la última limpieza general planificada. Antes de desplegarla deben estar definidos el esquema final, las relaciones, restricciones, índices y migraciones futuras. Los archivos de origen y las copias de seguridad no se borran. La BBDD nueva debe ser genérica y no depender de nombres o conceptos exclusivos de fotos y vídeos.

## P0 — Modelo de datos del manifiesto de copias y neutralidad del esquema

- [ ] Inventariar tablas, columnas, índices, claves, consultas y rutas que usan nombres específicos de medios (por ejemplo, `photos`, `photo_checker.db` o términos que impliquen solo imágenes/vídeos); clasificar cada elemento como legado específico o infraestructura genérica.
- [ ] Definir el modelo canónico genérico para archivos, catálogos, relaciones origen-destino, estado de integridad y ejecuciones. Mantener las tablas específicas de medios solo para las reglas de validación/historial que realmente sean exclusivas de ese flujo.
- [ ] Diseñar una transición única y explícita desde la BBDD actual al esquema nuevo. Se permite descartar los datos de la BBDD actual, pero solo después de confirmar la advertencia, conservar una copia de seguridad de la BBDD previa para contingencia y documentar exactamente qué se reinicia. No borrar archivos originales ni backups de usuario.
- [ ] Introducir versionado de esquema desde la primera versión y migraciones incrementales idempotentes para todos los cambios posteriores. Evitar que las futuras actualizaciones requieran volver a vaciar la BBDD.
- [ ] Desacoplar gradualmente la ruta/nombre físico de la base de datos de la identidad del producto; definir compatibilidad con instalaciones existentes que usan `/data/photo_checker.db` antes de cambiar el valor por defecto.
- [ ] Revisar la nomenclatura pública y las consultas para que el flujo genérico use nombres neutrales, sin cambiar el comportamiento específico de la búsqueda de duplicados de fotografías.
- [ ] Definir desde el inicio claves primarias/foráneas, `UNIQUE`, `CHECK` y política de borrado explícita; activar y verificar `PRAGMA foreign_keys=ON` en cada conexión.
- [ ] Diseñar los índices junto con las consultas principales: claves foráneas consultadas, catálogo/relación habilitada, ruta y destino de copia, estado/fecha de ejecución, incidencias por ejecución y búsquedas del Centro de salud. Evitar índices redundantes y validar los planes con `EXPLAIN QUERY PLAN`.
- [ ] Añadir pruebas de esquema que comprueben tablas, restricciones, índices, foreign keys y versión de BBDD en una instalación limpia; medir consultas representativas con volúmenes de prueba razonables.


- [ ] Definir la identidad de una copia como relación origen-destino + ruta relativa/origen; no asumir que `filepath` identifica una única copia.
- [ ] Documentar el tratamiento del esquema legado `backup_manifest(filepath PRIMARY KEY, ...)`: los datos de la BBDD antigua no se migrarán al esquema nuevo por decisión explícita, pero se respaldará la BBDD anterior y se verificará ese respaldo antes de la transición. Los archivos originales y backups físicos permanecen intactos.
- [ ] Actualizar escritores, lectores, verificación, recuperación y auditoría para consultar por copia/destino y evitar sobrescrituras entre destinos.
- [ ] Mantener compatibilidad con instalaciones que solo tienen el destino global tradicional.
- [ ] Añadir pruebas de transición única desde la BBDD antigua, creación limpia, mismo origen en dos destinos, re-ejecución de migraciones posteriores y rollback/errores de migración.


### Análisis inicial de consultas e índices de mayor impacto

Esta matriz parte de los SQL y esquemas presentes en la rama principal. Es una evaluación estática inicial; antes de fijar el diseño final hay que ejecutar las consultas con datos representativos y comprobar `EXPLAIN QUERY PLAN`. No se considerará optimizado un índice solo porque exista.

| Prioridad | Consulta/operación observada | Índice o decisión recomendada | Motivo y cautelas |
|---|---|---|---|
| P0 | Duplicados exactos: agrupar registros completados por CRC32 y tamaño en `operation_file_state` | Conservar como candidato un índice compuesto que empiece por `operation, state, source_crc, source_size`; comparar con uno más estrecho `(operation, state, source_crc, source_size)` y medir ambos | El índice actual `idx_operation_file_state_crc_groups` incluye además relación, ruta, destino, mtime y fecha. Puede cubrir más columnas de las necesarias y aumentar el coste de cada escritura. No añadir un índice CRC simple sin comparar el plan y la selectividad. CRC32 debe combinarse con tamaño para reducir colisiones candidatas; los duplicados definitivos se confirman por el criterio actual, sin ampliar la búsqueda fuera de extensiones fotográficas. |
| P0 | Recuperar estado de un archivo para una operación, relación, ruta de origen y destino | La PK actual `(operation, relation_id, filepath, destination_path)` ya sirve para igualdad sobre las cuatro columnas; mantener esa identidad en el modelo canónico | Evitar un índice duplicado con las mismas columnas. Si el modelo separa archivo y copia, indexar la tabla de relación/copia por su FK y clave natural. |
| P0 | Filtrar estado por operación/relación/estado | Evaluar si `idx_operation_file_state_state(operation, relation_id, state)` sigue siendo necesario junto a la PK y al índice CRC | El índice CRC empieza por `operation, state`, pero no por `operation, relation_id`; el índice de estado cubre otro orden. Confirmar con las consultas reales antes de conservar ambos. |
| P0 | Verificar el manifiesto legado: `SELECT filepath, backup_path, crc32, size FROM backup_manifest ORDER BY filepath` | En el modelo nuevo, índice/clave por relación de copia y ruta relativa; índice CRC para búsqueda de candidatos si esa tabla soporta duplicados | La consulta actual recorre todo el manifiesto ordenado; el coste dominante puede ser el acceso físico y el cálculo CRC, no SQL. El índice debe servir a búsquedas incrementales por archivo/destino, no solo a esta lectura completa. |
| P0 | Resolver copia por destino, comparar CRC y permitir múltiples destinos | Clave única compuesta que identifique inequívocamente la copia, por ejemplo relación/destino + archivo; índice sobre `(destination_id, relative_path)` si esa es la clave de lectura principal | No imponer unicidad solo por ruta de origen: un origen puede tener copias independientes en varios destinos. Ajustar nombres/columnas tras cerrar el modelo canónico. |
| P1 | Listar relaciones de backup activas: `WHERE enabled = 1 ORDER BY id` | Comparar índice actual `(enabled)` con `(enabled, id)`; si casi todas las relaciones están activas, medir si el índice aporta valor | `id` es PK y la consulta es pequeña normalmente; evitar mantener un índice de baja selectividad sin beneficio demostrado. La restricción `UNIQUE(source_path, destination_path)` ya crea su índice propio. |
| P1 | Historial más reciente: `ORDER BY id DESC LIMIT 1` en ejecuciones/escaneos/verificaciones | La PK entera normalmente ya resuelve esta consulta; no crear otro índice por `id` | Priorizar índices por filtros reales de estado/fecha y relaciones entre ejecuciones e incidencias. |
| P1 | Incidencias de una ejecución ordenadas por estado y ruta | La PK actual `(scan_id, filepath)` filtra por ejecución, pero no garantiza el orden por `status, filepath`; evaluar `(scan_id, status, filepath)` | Añadir solo si la consulta y el volumen de incidencias hacen relevante evitar el ordenamiento. El índice actual `backup_verification_issues(run_id)` cubre el filtro por ejecución, pero podría ser sustituido por un compuesto `(run_id, status, filepath)` si la UI consulta/ordena así. |
| P1 | Eventos por fecha, prioridad o categoría | El índice de timestamp sirve a la cronología; índices separados de prioridad/categoría solo si esas búsquedas se usan y son selectivas. Para filtro + orden, probar compuestos como `(category, timestamp DESC)` | Evitar tres índices aislados si la UI combina filtros; decidir según los SQL reales y sus planes. |
| P1 | Contadores del Centro de salud por estado y últimos resultados | Para el nuevo modelo, índice por entidad/operación y estado; para ejecuciones, `(catalog_id, started_at DESC)` o equivalente si ese es el patrón de consulta | No crear índices sobre las tablas legacy de fotos como sustituto del modelo genérico. El Centro de salud debe consultar tanto el flujo genérico como el legado que se conserve. |
| P1 | Búsqueda por CRC exacto | Añadir un índice que comience por CRC solo en la tabla que realmente almacena el checksum usado por esa consulta; considerar `(crc32, size)` o `(operation, state, crc32, size)` según el ámbito de búsqueda | Un índice únicamente en `crc32` puede ser adecuado para igualdad global, pero no reemplaza al índice compuesto si primero se filtra por operación/estado. No indexar CRCs de una tabla si el flujo consulta otra. |


### Resultado de benchmark sintético inicial (SQLite local)

Se hizo una prueba aislada en SQLite en memoria con 150.000 filas sintéticas de `operation_file_state`, manteniendo la clave primaria y el índice de estado, y comparando la consulta de agrupación por `source_crc, source_size` entre tres variantes. Se ejecutaron tres lecturas por variante y se tomó la media. Es una microprueba reproducible del patrón SQL, no una medición de NAS ni de la aplicación completa.

| Variante | Tiempo medio por consulta | Índice CRC adicional | Tamaño total de la BBDD |
|---|---:|---:|---:|
| Sin índice CRC | 153,9 ms | 0 | 22,8 MB |
| Índice compuesto estrecho `(operation, state, source_crc, source_size)` | 28,3 ms | 6,0 MB | 28,8 MB |
| Índice compuesto ancho actual, incluyendo relación/ruta/metadatos | 30,4 ms | 10,8 MB | 33,6 MB |

En esta muestra, el índice estrecho fue aproximadamente **5,4 veces más rápido** que no tener índice CRC y un **6,9 % más rápido** que el índice ancho; ocupó aproximadamente **4,8 MB menos** que el ancho. `EXPLAIN QUERY PLAN` mostró que ambos índices CRC permiten una búsqueda cubierta y eliminan el `TEMP B-TREE FOR GROUP BY`; sin ellos SQLite usó el índice de estado y creó ese árbol temporal.

**Decisión provisional:** el índice estrecho es mejor candidato para el esquema nuevo. No se debe convertir aún en una afirmación de rendimiento de producción: la prueba fue en memoria, con datos sintéticos, sin concurrencia y sin medir el coste de escrituras ni I/O de NAS. Antes de cerrar el diseño hay que repetir con duplicados deliberados, distribución realista, lecturas y escrituras mixtas, tamaño persistente y versiones de SQLite equivalentes a Docker/NAS. La prueba también debe verificar el filtro de extensiones fotográficas en la consulta real de duplicados; el benchmark SQL por sí solo no valida esa regla de negocio.

### Reglas de aceptación de rendimiento

- [ ] Registrar el SQL exacto de cada consulta crítica y el número aproximado de filas que procesa.
- [ ] Capturar `EXPLAIN QUERY PLAN` para duplicados por CRC+tamaño, caché por clave primaria, selección por destino, incidencias por ejecución, últimos resultados e informes del Centro de salud.
- [ ] Probar con datos sintéticos de distintos tamaños y distribución de CRC; comparar tiempo de lectura, tiempo de escritura y tamaño de la BBDD para los índices candidatos.
- [ ] Confirmar que la consulta de duplicados limita el universo a extensiones fotográficas admitidas; vídeos, `.MODD` y otros tipos no entran en el cálculo CRC ni en el progreso de esa búsqueda.
- [ ] Mantener solo índices que mejoren una consulta real o respalden una restricción/clave foránea necesaria. Revisar solapamientos y eliminar duplicados en el esquema inicial.
- [ ] Habilitar `PRAGMA foreign_keys=ON` en cada conexión SQLite; la política actual de `connect_db` configura timeout/WAL, pero no activa todavía explícitamente las claves foráneas.

**Criterios de aceptación:** el mismo archivo de origen puede tener dos copias independientes con CRC32/tamaño/ruta verificados sin que una sustituya a la otra; una operación genérica puede funcionar con archivos no multimedia sin depender de tablas llamadas `photos` ni de semántica exclusiva de medios.

## P1 — Verificación y Centro de salud coherentes

- [ ] Derivar los destinos verificables de las relaciones de catálogo persistidas, sin exigir que exista el destino global `backup_destination_dir` cuando el catálogo utiliza otro.
- [ ] Tratar cada destino inaccesible como un error explícito de esa relación; nunca convertir un volumen desmontado en una falsa oleada de archivos borrados.
- [ ] Alinear el Centro de salud con los flujos tradicional y genérico. Mostrar de qué catálogo/destino proceden los contadores y no presentar un historial tradicional como resumen completo de operaciones genéricas.
- [ ] Añadir pruebas para destino global ausente, destino de catálogo alternativo, varios destinos, catálogo deshabilitado, manifiesto vacío y errores parciales.
- [ ] Conservar la naturaleza de solo lectura de la verificación y de la auditoría.

**Criterio de aceptación:** el estado presentado corresponde a los catálogos y destinos configurados; los fallos de acceso se distinguen de los archivos realmente ausentes.

## P2 — Refactorización interna incremental

- [ ] Separar `filesystem_backup.py` por responsabilidades, empezando por límites de servicio/repository e interfaces pequeñas; evitar una reescritura de una sola vez.
- [ ] Extraer de `app.py` inicialización/migraciones de base de datos y separar las lecturas normales de configuración de las tareas de inicialización.
- [ ] Mantener las rutas HTTP como adaptadores y mover lógica de negocio a servicios que puedan probarse sin Flask.
- [ ] Centralizar la política de conexiones SQLite, timeout y transacciones; revisar las conexiones del gestor de tareas.
- [ ] Documentar el alcance de los locks locales al proceso y comprobar el modo de despliegue antes de introducir colas distribuidas.
- [ ] Ejecutar la suite completa, pruebas de migración, build Docker y validación en NAS/Portainer antes de cerrar la fase.

**Criterio de aceptación:** cambios estructurales pequeños, cubiertos por pruebas y sin cambios involuntarios en las interfaces públicas ni en la configuración existente.

## Política de transición de BBDD

- La pérdida de datos de la BBDD actual está autorizada para esta transición, pero debe ocurrir una sola vez y estar explícitamente documentada en la versión de despliegue.
- Antes de reinicializar, crear una copia de contingencia de la BBDD y verificar que existe; no hace falta conservar sus datos en el modelo nuevo, pero sí poder investigar o volver atrás si el despliegue falla.
- La transición debe ser idempotente: reiniciar o volver a arrancar la aplicación no debe volver a borrar datos nuevos.
- Después de la transición, cualquier evolución del esquema se hará mediante migraciones versionadas y pruebas; no mediante borrado general.
- Los índices se eligen a partir de patrones reales de consulta y cardinalidad, no por añadir índices indiscriminadamente a cada columna.

## Límites de alcance

- No reintroducir similitud perceptual de fotografías ni hashes visuales.
- Mantener CRC32 para detección de corrupción accidental y duplicados exactos, sin presentarlo como protección criptográfica.
- No hacer destructivas la auditoría ni la prueba de recuperación aislada.
- No cambiar los datos de origen ni ejecutar una restauración real durante las pruebas unitarias.
- La aprobación de CI no sustituye la prueba de recuperación en el NAS real.
