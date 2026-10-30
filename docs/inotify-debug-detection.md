# Diagnóstico de detección de cambios mediante inotify

Esta opción permite comprobar, en el propio Synology, si DataSentinel recibe eventos del sistema de archivos cuando los ficheros se modifican desde Windows mediante SMB.

## Activación

En el servicio Docker de DataSentinel, establece:

```yaml
DATASENTINEL_INOTIFY_DEBUG: "true"
```

Recrea el contenedor para aplicar la variable. Para desactivarlo, vuelve a `"false"`.

## Qué observa

- Solo las rutas de origen de los catálogos habilitados que estén configurados en DataSentinel.
- Escrituras completadas (`WRITE_CLOSED`, evento Linux equivalente a `IN_CLOSE_WRITE`).
- Renombrados o sustituciones atómicas (`FILE_MOVED`).
- Creación y eliminación de directorios y eliminación de ficheros.

Los avisos de escritura se generan al cerrarse el fichero, no por cada fragmento escrito. Se agrupan notificaciones repetidas durante una ventana breve. Se omiten directorios de metadatos conocidos de Synology y nombres típicos de ficheros temporales.

## Dónde consultar los mensajes

Los mensajes aparecen en el log de DataSentinel y en la salida del contenedor, con el prefijo `INOTIFY_CHANGE`. Al arrancar también se registra cada catálogo observado con `INOTIFY_DEBUG`.

## Límites deliberados de esta prueba

El observador es exclusivamente diagnóstico. No abre ni lee el contenido de los ficheros, no calcula CRC, no valida formatos, no crea tareas, no actualiza SQLite y no realiza copias o movimientos. Los eventos `modified` intermedios se ignoran intencionadamente; se registra el cierre de escritura para evitar ruido durante una transferencia SMB.

La prueba debe realizarse modificando desde un equipo Windows, a través de SMB, ficheros de prueba dentro de las rutas de origen configuradas. La recepción de eventos debe confirmarse en el log del contenedor. La detección depende de que el volumen observado sea un sistema de archivos local Linux visible para inotify; no demuestra que los eventos se propaguen desde un almacenamiento remoto montado por red.
