# Diagnóstico de detección de cambios mediante inotify

Esta opción permite comprobar si Synology recibe eventos inotify cuando los ficheros se crean, modifican o eliminan desde Windows mediante SMB.

## Activación

En el servicio Docker de DataSentinel, establece:

```yaml
DATASENTINEL_INOTIFY_DEBUG: "true"
DATASENTINEL_INOTIFY_DEBUG_PATH: "/media/Video/Test"
```

La ruta debe existir dentro de uno de los orígenes de catálogo habilitados. Recrea el contenedor para aplicar las variables. Para desactivar el observador, establece `DATASENTINEL_INOTIFY_DEBUG: "false"`.

La ruta de prueba puede cambiarse mediante `DATASENTINEL_INOTIFY_DEBUG_PATH`. Si no se especifica, se utiliza `/media/Video/Test`.

## Alcance y consumo

- Se observa exclusivamente la carpeta de prueba indicada.
- El observador se programa con `recursive=False`: no recorre subdirectorios ni instala watches sobre el resto del catálogo.
- La carpeta debe estar dentro de un origen de catálogo habilitado; las rutas externas se rechazan.
- Si la carpeta no existe o no es accesible, el observador no arranca y DataSentinel continúa funcionando.

## Eventos registrados

- Escritura completada: `WRITE_CLOSED` (equivalente a `IN_CLOSE_WRITE`).
- Renombrado o sustitución: `FILE_MOVED`.
- Creación/eliminación de directorios: `DIRECTORY_CREATED`, `DIRECTORY_DELETED`.
- Eliminación de ficheros: `FILE_DELETED`.

Los avisos de escritura se generan al cerrarse el fichero, no por cada fragmento escrito. Se agrupan notificaciones repetidas durante una ventana breve. Se omiten directorios de metadatos conocidos de Synology y nombres típicos de ficheros temporales.

## Prueba desde Windows

Desde un equipo Windows, abre la carpeta compartida SMB correspondiente a `/media/Video/Test` y crea, modifica, renombra y elimina uno o varios ficheros de prueba. Consulta los logs del contenedor y busca el prefijo `INOTIFY_CHANGE`. Al arrancar debe aparecer un mensaje `INOTIFY_DEBUG` indicando la única carpeta observada.

## Límites deliberados

El observador es exclusivamente diagnóstico. No abre ni lee el contenido de los ficheros, no calcula CRC, no valida formatos, no crea tareas, no actualiza SQLite y no realiza copias o movimientos. Esta PR no activa backups ni comprobaciones de integridad automáticos.

La recepción de eventos depende de que el volumen sea un sistema de archivos local Linux visible para inotify. La prueba no demuestra que los eventos se propaguen desde un almacenamiento remoto montado por red.
