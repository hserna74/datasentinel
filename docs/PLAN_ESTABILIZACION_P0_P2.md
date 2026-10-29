# Plan de estabilización P0–P2

Este plan prioriza coherencia de datos y comportamiento antes de refactorizar módulos. Los cambios deben ser compatibles con bases SQLite existentes y no destructivos. También aborda la neutralidad del dominio en el esquema: los componentes genéricos no deben depender de nombres o conceptos exclusivos de fotos y vídeos.

## P0 — Modelo de datos del manifiesto de copias y neutralidad del esquema

- [ ] Inventariar tablas, columnas, índices, claves, consultas y rutas que usan nombres específicos de medios (por ejemplo, `photos`, `photo_checker.db` o términos que impliquen solo imágenes/vídeos); clasificar cada elemento como legado específico o infraestructura genérica.
- [ ] Definir el modelo canónico genérico para archivos, catálogos, relaciones origen-destino, estado de integridad y ejecuciones. Mantener las tablas específicas de medios solo para las reglas de validación/historial que realmente sean exclusivas de ese flujo.
- [ ] Diseñar una migración versionada e idempotente que preserve registros, claves y relaciones de bases de datos existentes. No eliminar ni renombrar tablas en producción sin migración, compatibilidad temporal y pruebas de rollback/recuperación.
- [ ] Desacoplar gradualmente la ruta/nombre físico de la base de datos de la identidad del producto; definir compatibilidad con instalaciones existentes que usan `/data/photo_checker.db` antes de cambiar el valor por defecto.
- [ ] Revisar la nomenclatura pública y las consultas para que el flujo genérico use nombres neutrales, sin cambiar el comportamiento específico de la búsqueda de duplicados de fotografías.


- [ ] Definir la identidad de una copia como relación origen-destino + ruta relativa/origen; no asumir que `filepath` identifica una única copia.
- [ ] Añadir una migración idempotente desde el esquema legado `backup_manifest(filepath PRIMARY KEY, ...)`, conservando todos los registros que puedan recuperarse y sin borrar datos de usuario.
- [ ] Actualizar escritores, lectores, verificación, recuperación y auditoría para consultar por copia/destino y evitar sobrescrituras entre destinos.
- [ ] Mantener compatibilidad con instalaciones que solo tienen el destino global tradicional.
- [ ] Añadir pruebas de migración desde DB antigua, mismo origen en dos destinos, re-ejecución de migración y rollback/errores de migración.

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

## Límites de alcance

- No reintroducir similitud perceptual de fotografías ni hashes visuales.
- Mantener CRC32 para detección de corrupción accidental y duplicados exactos, sin presentarlo como protección criptográfica.
- No hacer destructivas la auditoría ni la prueba de recuperación aislada.
- No cambiar los datos de origen ni ejecutar una restauración real durante las pruebas unitarias.
- La aprobación de CI no sustituye la prueba de recuperación en el NAS real.
