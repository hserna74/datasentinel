# Backup Sentinel — evolución de DataSentinel

## Objetivo

Convertir DataSentinel en la capa de integridad y control de calidad de Backup Sentinel. DataSentinel no debe limitarse a comprobar que un archivo se puede copiar: debe decidir, con evidencia registrada, si el origen es apto para entrar en un punto de recuperación y si la copia resultante es íntegra y recuperable.

La evolución se desarrolla en esta rama, sin modificar `main` ni desplegar cambios sobre el servidor hasta completar pruebas.

## Qué aporta ya DataSentinel

- Catálogo SQLite e historial de operaciones.
- Validación semántica de imágenes mediante Pillow y HEIF; RAW mediante ExifTool; vídeo mediante ffprobe; audio mediante ffprobe/FFmpeg; PDF mediante su validador.
- Estados explícitos `VALIDATED`, `INVALID` y `UNVALIDATED` en la validación de archivos.
- Exclusión de archivos no aptos en el flujo de copia de archivos.
- Copia temporal, verificación CRC32 y sustitución del archivo de destino solo después de comprobar la copia.
- Verificación independiente de copias y simulacro acotado de recuperación.
- Interfaz web, eventos, progreso, notificaciones y ejecución en Docker.

## Límites que deben corregirse

- CRC32 sirve para detectar errores accidentales, pero no es suficiente como huella de integridad del nuevo catálogo. Se adoptará SHA-256 para manifiestos y comprobaciones nuevas. Los registros CRC32 existentes se conservarán para compatibilidad histórica.
- La caché basada en metadatos no será prueba suficiente para autorizar un nuevo Recovery Point. La política estricta calculará hashes del contenido cuando corresponda.
- La copia actual es principalmente archivo a archivo; no representa ejecuciones atómicas por unidad protegida con manifiesto, estados de staging y publicación del snapshot.
- La retención actual no constituye una política completa e independiente por unidad protegida, y no garantiza por sí sola la protección de Recovery Points.
- Faltan adaptadores de consistencia para bases de datos, Docker, libvirt/VM y recuperación bare-metal.
- La comprobación de que una ruta existe no demuestra que sea el montaje NAS esperado. El destino necesita una validación de identidad del montaje y de lectura/escritura antes de cualquier operación.

## Regla de admisión: fail closed

Cada unidad protegida tendrá una política propia. Una ejecución solo podrá publicar un Recovery Point si se cumplen todos los controles obligatorios:

1. El origen existe, es el origen configurado y no está vacío por un fallo de montaje.
2. La estrategia de consistencia específica de la unidad se ha completado.
3. Los validadores configurados han devuelto un estado aceptable. `INVALID`, `UNVALIDATED`, timeout, herramienta ausente o error se consideran bloqueo por defecto; solo se permitirá una excepción si la política de esa unidad la autoriza expresamente y queda auditada.
4. Se ha calculado la huella SHA-256 del contenido capturado.
5. El destino corresponde al recurso configurado, está montado, es escribible y supera las comprobaciones de capacidad.
6. La copia de staging se ha leído y verificado contra el manifiesto.
7. El manifiesto y el catálogo se han confirmado. Solo entonces el snapshot pasa a estado `VALIDATED` y puede ser visible como Recovery Point.

Cualquier fallo deja la ejecución como `BLOCKED`, `FAILED` o `INCOMPLETE`; no se publica el snapshot y no se ejecuta retención. Nunca se poda una copia anterior para compensar una ejecución fallida.

## Modelo de unidad protegida

Cada unidad tiene configuración autónoma, sin heredar parámetros operativos de una configuración global:

- identificador y nombre;
- tipo de adaptador: filesystem, Docker, PostgreSQL, libvirt/VM o sistema;
- orígenes y dependencias explícitas;
- periodicidad;
- hooks pre/post, timeout y política de fallo;
- consistencia y validadores obligatorios;
- retención propia;
- reglas de validación y excepciones;
- opciones de restauración y destino alternativo.

La configuración global se limita al destino, credenciales, cifrado, registro, notificaciones y parámetros de seguridad comunes.

## Modelo de almacenamiento y catálogo

- SQLite como catálogo transaccional: protected_items, runs, snapshots, manifests, objects, validation_results, restore_jobs y audit_events.
- UUID por ejecución y snapshot; asociación inequívoca entre ambos.
- Manifiesto JSON versionado con SHA-256, tamaño, ruta relativa y metadatos admitidos.
- Escritura en staging, validación de lectura y publicación mediante operación atómica cuando el sistema de archivos de destino la garantice. Si SMB no ofrece las garantías necesarias, se utilizará un protocolo de publicación recuperable con marcador de estado y reconciliación al arrancar.
- Cifrado autenticado mediante biblioteca criptográfica mantenida; no se implementará criptografía propia. La clave de recuperación no residirá únicamente en el NAS.
- Los snapshots protegidos como Recovery Points quedan excluidos de la rotación hasta que el usuario retire explícitamente esa protección.

## Adaptadores y consistencia

- Filesystem: recorrido seguro, exclusiones por unidad, enlaces y metadatos con política explícita.
- Docker: inventario de contenedores, imágenes, configuración, bind mounts y volúmenes; datos persistentes con procedimientos específicos. No se asumirá que copiar un volumen activo es consistente.
- Bases de datos: dumps nativos o mecanismos de snapshot soportados por el motor; nunca copiar directamente archivos de una base viva sin coordinación.
- libvirt/VM: XML y dependencias; backup mediante API/mecanismo de bloque consistente o apagado coordinado aprobado. No copiar qcow2 activo a ciegas.
- Sistema: bundle de recuperación de configuración, paquetes, usuarios, red, almacenamiento, servicios y manifiestos de infraestructura.

## Restauración

La restauración exige un snapshot validado. Por defecto se recupera a una ruta alternativa. Sobrescrituras, restauraciones sobre servicios activos y acciones destructivas requieren confirmación explícita. Se registran el origen, destino, snapshot, archivos, validaciones y resultado. Se incluirán pruebas de recuperación aisladas y un flujo de recuperación bare-metal documentado.

## Docker y seguridad de despliegue

- Despliegue Docker Compose, con volúmenes explícitos y mínimos.
- Los orígenes se montan en solo lectura siempre que sea posible.
- El destino se monta por separado y no se acepta por el mero hecho de que exista una carpeta.
- No se montará el socket Docker en el contenedor web general. Las operaciones que requieran control del daemon se aislarán en un adaptador/agente con permisos limitados y comandos permitidos.
- La interfaz no se expondrá públicamente por defecto.
- Los secretos no se guardan en Git ni en la base de datos en claro.
- El recurso NAS definitivo de este despliegue es `//192.168.5.138/NetBackup`, montado en el host en `/mnt/backup-sentinel/NetBackup`. Mientras no se confirme el montaje y el acceso de lectura/escritura, no se inicializa repositorio ni se ejecutan copias reales.

## Fases de implementación

1. **Fundación y migración compatible:** mantener el catálogo y las validaciones existentes; añadir modelo de unidades, ejecuciones, resultados de calidad y manifiestos SHA-256.
2. **Motor filesystem:** staging, manifiesto, verificación integral, publicación recuperable, historial y restauración granular.
3. **Destino y retención:** identidad del montaje, comprobación de escritura/capacidad, retención por unidad y Recovery Points protegidos.
4. **Adaptadores:** Docker, bases de datos, libvirt/VM y sistema.
5. **Interfaz:** unidades, estado de admisión, historial, explorador, comparación y restauración.
6. **Pruebas y despliegue:** pruebas unitarias, integración, corrupción inducida, interrupciones, SMB, restauración real en laboratorio y recuperación bare-metal.

## Criterios de aceptación

- Un archivo inválido o no validado no entra en un snapshot validado.
- Un destino equivocado, desmontado o no escribible bloquea la ejecución antes de copiar.
- Una copia alterada durante o después de la escritura no se publica.
- Una ejecución incompleta nunca ejecuta retención.
- Un Recovery Point protegido no se elimina por rotación.
- Restaurar a una ubicación alternativa no modifica el origen ni el backup.
- Las pruebas de recuperación verifican contenido restaurado, no solo existencia de archivos.
- Ninguna prueba usa el NAS real ni datos productivos hasta que el destino esté autorizado y validado.
