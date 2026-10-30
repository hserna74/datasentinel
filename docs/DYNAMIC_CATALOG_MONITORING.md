# Supervisión dinámica de catálogos (INOTIFY)

La supervisión dinámica utiliza INOTIFY del kernel Linux a través de Watchdog. Se configura por catálogo y vigila exclusivamente su ruta de **origen**. Los destinos de backup nunca se programan como raíces de vigilancia.

## Watches requeridos

La opción se persiste en la tabla SQLite `filesystem_catalog_settings`, con `source_path` como clave del catálogo. Es independiente de `filesystem_backup_relations`: varias relaciones/destinos que apunten al mismo origen comparten la misma política dinámica. Los catálogos existentes se inicializan con supervisión desactivada.

INOTIFY necesita un watch por cada directorio del árbol supervisado; no hace falta un watch por fichero. Watchdog en modo recursivo administra esos watches mediante un grupo recursivo por ruta de origen distinta. En la versión de Watchdog fijada por el proyecto, cada raíz programada consume una instancia INOTIFY; catálogos que comparten exactamente el mismo origen comparten el grupo y sus eventos se distribuyen a cada relación. Evita programar un observador independiente por subdirectorio, ya que multiplicaría las instancias.

En el NAS de referencia se han contado aproximadamente 29.593 directorios entre los dos orígenes. La aplicación exige que `fs.inotify.max_user_watches` sea al menos el doble del número estimado de directorios, para dejar margen a crecimiento y otros procesos. Con el inventario actual, el valor recomendado es **65.536**.

Con unos 29.593 watches realmente activos, la memoria del kernel consumida por INOTIFY se estima del orden de decenas de MiB (aproximadamente 1 KiB por watch); el límite configurado no reserva toda esa memoria por adelantado. Debe comprobarse el uso real en el NAS tras activar la función.

## Comprobación temporal en el NAS (host, no dentro del contenedor)

Consultar los límites actuales:

```sh
cat /proc/sys/fs/inotify/max_user_watches
cat /proc/sys/fs/inotify/max_user_instances
cat /proc/sys/fs/inotify/max_queued_events
```

Contar de nuevo los directorios de los orígenes reales del NAS:

```sh
find /volume2/photo /volume2/Grabaciones -type d | wc -l
```

Para probar el valor propuesto, desde una sesión SSH con privilegios root en el NAS:

```sh
echo 65536 > /proc/sys/fs/inotify/max_user_watches
cat /proc/sys/fs/inotify/max_user_watches
```

El cambio directo es temporal y puede perderse al reiniciar DSM. No debe intentarse escribir este sysctl desde el contenedor DataSentinel: es un límite del kernel del host y se comparte entre procesos del mismo UID.

## Persistencia en Synology DSM

En DSM, se puede utilizar **Panel de control → Programador de tareas → Crear → Tarea desencadenada → Script definido por el usuario**. Configurar el usuario como `root` y el evento como **Arranque**. Un script de referencia es:

```sh
#!/bin/sh
WATCHES=65536
sleep 90
echo "$WATCHES" > /proc/sys/fs/inotify/max_user_watches
cat /proc/sys/fs/inotify/max_user_watches
```

La espera permite que finalicen las tareas tempranas de arranque que pudieran restablecer el valor. Verificar el resultado después del arranque del NAS y después de actualizaciones de DSM. La persistencia debe probarse en la versión concreta de DSM antes de considerar la supervisión dinámica operativa.

## Otros límites

- `max_user_instances=128` es suficiente para los dos orígenes actuales. Con la versión de Watchdog fijada por `requirements.txt` (`>=4,<7`), cada raíz programada recursivamente crea una instancia INOTIFY; se reserva además una instancia de margen y otra si está activado el watcher de diagnóstico. El requisito exacto se calcula al iniciar y se registra en los logs.
- `max_queued_events=16384` limita la cola de eventos por instancia. INOTIFY puede descartar eventos si la cola se desborda; la reconciliación periódica sigue siendo necesaria para recuperar cambios que no se hayan procesado.
- Si el límite de watches no deja al menos el doble de margen respecto al árbol actual, DataSentinel no inicia nuevos watches y registra un error explícito. No informa de cobertura dinámica completa cuando el kernel no ofrece capacidad suficiente.
- Los límites son por UID real y se comparten con otros programas. El margen de capacidad ayuda, pero debe tenerse en cuenta el uso de otros servicios.

## Verificación tras activar

1. Confirmar en los logs que la supervisión dinámica se inició y revisar el número de directorios estimados.
2. Probar escritura/cierre, renombrado, borrado y creación de directorios desde SMB.
3. Verificar que cada fichero cambiado pasa por validación estructural y cálculo CRC desde la cola persistente.
4. Revisar que `files.last_checked` cambia después de la comprobación y que `operation_file_state.verified_at` solo se establece cuando el validador estructural confirma el fichero.
5. Mantener la reconciliación periódica como red de seguridad frente a desbordamientos, interrupciones y directorios no cubiertos.

Referencias:
- Linux `inotify(7)`: https://man7.org/linux/man-pages/man7/inotify.7.html
- Watchdog, vigilancia recursiva: https://python-watchdog.readthedocs.io/en/latest/quickstart.html
- Guía técnica de límites INOTIFY en Synology DSM: https://www.syncovery.com/documentation/raising-inotify-limits/
