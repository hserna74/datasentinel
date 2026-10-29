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
- [ ] Añadir una migración idempotente desde el esquema legado `backup_manifest(filepath PRIMARY KEY, ...)`, conservando todos los registros que puedan recuperarse y sin borrar datos de usuario.
- [ ] Actualizar escritores, lectores, verificación, recuperación y auditoría para consultar por copia/destino y evitar sobrescrituras entre destinos.
- [ ] Mantener compatibilidad con instalaciones que solo tienen el destino global tradicional.
- [ ] Añadir pruebas de transición única desde la BBDD antigua, creación limpia, mismo origen en dos destinos, re-ejecución de migraciones posteriores y rollback/errores de migración.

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
