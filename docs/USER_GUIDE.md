# Manual de usuario de DataSentinel

**Guía práctica para instalar, configurar y utilizar DataSentinel.**

DataSentinel es una aplicación web desplegable con Docker que ayuda a revisar la integridad de archivos, administrar copias de seguridad, verificar copias existentes y consultar incidencias e historial.

> **Importante:** DataSentinel complementa una estrategia de copias de seguridad; no la sustituye. Antes de usarlo sobre datos importantes, configura un destino de prueba y valida el procedimiento de recuperación. Los nombres de menús pueden variar ligeramente entre versiones.

## Índice

1. [Qué hace DataSentinel](#1-qué-hace-datasentinel)
2. [Requisitos y conceptos](#2-requisitos-y-conceptos)
3. [Instalación con Docker](#3-instalación-con-docker)
4. [Primera configuración](#4-primera-configuración)
5. [Operaciones principales](#5-operaciones-principales)
6. [Programar tareas](#6-programar-tareas)
7. [Centro de salud e historial](#7-centro-de-salud-e-historial)
8. [Notificaciones](#8-notificaciones)
9. [Seguridad y restauración](#9-seguridad-y-restauración)
10. [Problemas habituales](#10-problemas-habituales)
11. [Lista de comprobación](#11-lista-de-comprobación)

## 1. Qué hace DataSentinel

Según las funciones disponibles en la versión instalada, DataSentinel permite:

- Examinar catálogos de archivos y registrar incidencias de integridad.
- Calcular y comparar CRC32 para detectar cambios o discrepancias. CRC32 es una comprobación de integridad, no una prueba criptográfica de autenticidad.
- Crear copias incrementales y mantener manifiestos y cachés para acelerar operaciones posteriores.
- Verificar una copia de seguridad frente a la información de referencia sin modificar los archivos verificados.
- Localizar duplicados exactos y exportar candidatos para revisión.
- Consultar historial, tareas, estadísticas, informes y estado general.
- Programar análisis, copias y verificaciones.
- Enviar notificaciones opcionales por correo para los flujos que las soportan y mediante webhook según la configuración.

La aplicación no garantiza por sí sola que el hardware de almacenamiento esté sano ni que una copia pueda recuperarse correctamente: comprueba los archivos y estados que tiene configurados y accesibles.

## 2. Requisitos y conceptos

- Docker Engine con Docker Compose, o Synology Container Manager.
- Acceso de lectura al origen que se desea analizar.
- Un destino de copia separado y con espacio suficiente si se usarán copias.
- Un volumen persistente para los datos internos de DataSentinel.
- Una versión de imagen publicada y validada para el entorno donde se desplegará.

**Conceptos:**

- **Origen:** directorio o volumen que contiene los archivos originales.
- **Destino:** ubicación donde DataSentinel guarda la copia.
- **Catálogo:** conjunto de archivos configurado para una operación.
- **CRC32:** valor de comprobación usado para comparar el contenido de un archivo.
- **Manifiesto:** registro utilizado para contrastar los archivos de la copia.
- **Cola de tareas:** lista persistente de trabajos en curso, pendientes o finalizados.
- **Cuarentena:** ubicación donde se conserva un original apartado durante ciertas acciones, como una restauración.

## 3. Instalación con Docker

Crea un archivo `docker-compose.yml` adaptando las rutas a tu NAS o servidor:

```yaml
services:
  datasentinel:
    image: hserna74/datasentinel:1.0
    container_name: datasentinel
    environment:
      APP_LANGUAGE: es
      READ_ONLY_MODE: "false"
      DATASENTINEL_BACKUP_CACHE_TTL_SECONDS: "604800"
    volumes:
      - /ruta/real/origen:/media/photos:ro
      - /ruta/real/copias:/media/backup
      - /ruta/real/datos-datasentinel:/data
    ports:
      - "8085:5000"
    restart: unless-stopped
```

La etiqueta de imagen, las variables y las rutas del ejemplo deben contrastarse con la versión que vayas a desplegar. Sustituye todas las rutas de ejemplo. El montaje `:ro` hace que Docker exponga el origen en solo lectura, una protección adicional recomendada.

Desde la carpeta que contiene el archivo:

```bash
docker compose pull
docker compose up -d
docker compose ps
docker compose logs --tail=200 datasentinel
```

Abre `http://IP-DEL-SERVIDOR:8085` desde una red de confianza. Cambia el puerto si ya está ocupado. No publiques el servicio directamente en Internet sin controles de acceso adecuados.

## 4. Primera configuración

### 4.1 Configura los volúmenes

Comprueba que los directorios del host existen y que el contenedor puede leer el origen, escribir en el destino y conservar sus datos en el volumen persistente. Las rutas introducidas en la interfaz son las rutas **dentro del contenedor**, no necesariamente las rutas del host.

### 4.2 Configura los catálogos y relaciones

En **Configuración**, revisa los catálogos y las relaciones entre sistemas de archivos. Para cada relación:

1. Asigna un nombre que identifique claramente el conjunto de datos.
2. Introduce la ruta de origen dentro del contenedor.
3. Introduce un destino de copia si necesitas operaciones de backup; puede dejarse vacío para catálogos de solo análisis cuando la interfaz lo permita.
4. Mantén activada la opción de origen de solo lectura si no necesitas escribir en él.
5. Activa la relación y guarda los cambios.

No configures como destino una carpeta que se encuentre dentro del origen si eso puede provocar que la copia se vuelva a incluir en el siguiente análisis. Usa rutas claramente separadas.

### 4.3 Revisa los tipos y exclusiones

La configuración permite clasificar extensiones como Fotos, Vídeos u Otros y definir exclusiones globales de extensiones y carpetas. Las exclusiones globales afectan a los flujos indicados por la interfaz, incluidos análisis y copias. Comprueba la lista antes de iniciar una operación: un archivo excluido no se procesará como uno incluido.

### 4.4 Prueba antes de usar datos reales

Empieza con un directorio pequeño que contenga archivos de prueba y un destino vacío. Ejecuta un análisis, una copia y una verificación. Comprueba el historial y realiza una restauración de prueba de un archivo que puedas reemplazar sin consecuencias. No uses el primer ensayo sobre tu única copia de archivos irremplazables.

## 5. Operaciones principales

### 5.1 Comprobación de integridad

1. Abre la sección de integridad o catálogo.
2. Selecciona el catálogo correspondiente.
3. Inicia la operación y sigue el progreso.
4. Al finalizar, revisa el resumen y los archivos con incidencias.
5. Exporta el informe disponible si necesitas conservarlo o compartirlo.

La caché puede evitar volver a leer archivos que no han cambiado durante el periodo de validez configurado. Los archivos nuevos o modificados se vuelven a comprobar. Si necesitas una validación completa, revisa la configuración y las opciones de la versión instalada para confirmar que la operación fuerza la lectura que necesitas.

### 5.2 Copia de seguridad

1. Habilita las copias en Configuración.
2. Comprueba que cada catálogo seleccionado tiene un destino correcto y escribible.
3. Inicia la copia desde la sección de copias.
4. Sigue el progreso en la página de la operación o en la cola de tareas.
5. Revisa el estado final, los errores y el historial.

La copia incremental puede omitir archivos que no requieren actualización. Un trabajo con incidencias no debe considerarse una copia íntegra sin revisar el detalle. Conserva además una copia independiente cuando los datos sean importantes.

### 5.3 Verificación de copias

La verificación independiente compara la copia con el manifiesto de referencia. Está diseñada como una comprobación de solo lectura: no repara ni modifica los archivos o el manifiesto.

1. Abre **Verificación de copias**.
2. Selecciona los catálogos disponibles y pulsa **Verificar**.
3. Espera a que termine; si fuera necesario, usa la opción de detener.
4. Revisa el estado, el número de archivos verificados, ausentes, con CRC distinto y con errores.
5. Abre las incidencias y corrige la causa antes de dar la copia por válida.

Una verificación no sustituye una prueba de restauración. Si el manifiesto falta o está desactualizado, investiga el estado de la copia y no supongas que un resultado sin errores confirma todos los archivos.

### 5.4 Duplicados exactos

La búsqueda localiza archivos que coinciden según los criterios de identidad usados por la aplicación (CRC32 y tamaño). Una coincidencia es una candidata a duplicado, no una decisión automática sobre qué archivo conservar.

1. Ejecuta la búsqueda para el catálogo adecuado.
2. Revisa las rutas y los grupos devueltos.
3. Exporta los candidatos a CSV si necesitas revisarlos fuera de la aplicación.
4. Selecciona solo los archivos cuya eliminación hayas confirmado.

**Precaución:** borrar archivos puede ser irreversible. No selecciones un lote completo sin revisar las rutas, mantener una copia y comprobar que las aplicaciones que dependen de esos archivos no los necesitan. Si dudas, no borres.

### 5.5 Cola de tareas e historial

Consulta la cola para conocer el estado y progreso de trabajos. Puede ayudar a identificar tareas pendientes, canceladas, fallidas o recuperadas tras una interrupción. El historial y las estadísticas sirven para comparar ejecuciones y localizar tendencias; revisa siempre la fecha y el catálogo de cada registro.

### 5.6 Exportaciones

Cuando una pantalla ofrezca exportación CSV, descarga el informe y comprueba que corresponde a la ejecución correcta. Los CSV pueden incluir rutas internas y nombres de archivo: revisa y elimina información sensible antes de compartirlos públicamente.

## 6. Programar tareas

En **Programador de tareas**:

1. Crea una programación y asígnale un nombre descriptivo.
2. Elige el tipo de operación.
3. Selecciona los catálogos que deben participar.
4. Selecciona los días de la semana y la hora.
5. Activa y guarda la programación.
6. Revisa que aparezca en la lista y que las próximas ejecuciones se reflejen en la cola.

La hora se interpreta en la zona horaria local del servidor que ejecuta el contenedor. Asegúrate de que la hora del host es correcta. Desde la lista puedes editar, pausar o reanudar, ejecutar ahora o cancelar futuras ejecuciones, según las opciones que muestre la versión.

Las tareas programadas comparten la cola de tareas de la aplicación. No programes varias operaciones pesadas simultáneas sin comprobar los recursos disponibles. Después de cambiar rutas, desactivar catálogos o deshabilitar las copias, revisa las programaciones: una tarea puede omitirse si los catálogos seleccionados ya no son válidos o si la función necesaria está deshabilitada.

## 7. Centro de salud e historial

El **Centro de salud** presenta un resumen de los resultados guardados del último análisis de integridad, la última copia y la última verificación. Es una vista informativa: abrir la página no ejecuta automáticamente nuevas comprobaciones.

La antigüedad máxima aceptada para la última verificación independiente se configura con la variable de entorno `DATASENTINEL_MAX_VERIFICATION_AGE_HOURS` (de 1 a 8760 horas; por defecto, 168 horas o siete días). Si la última verificación supera ese umbral, el estado general pasa a advertencia y la página recomienda ejecutar otra. Este indicador no inicia tareas ni envía correo automáticamente.

- **Crítico:** hay archivos dañados o ausentes, o incidencias en la verificación de copias.
- **Advertencia:** faltan resultados necesarios o hay problemas de disponibilidad, manifiesto o ejecución.
- **Correcto:** los datos guardados no muestran los problemas que la comprobación reconoce.

Interpreta el estado junto con la fecha y el detalle. Un estado correcto no garantiza que todas las operaciones futuras vayan a funcionar ni que una copia sea recuperable. Establece una rutina para revisar los resultados recientes, especialmente tras una actualización, un cambio de volumen o una incidencia de almacenamiento.

## 8. Notificaciones

### 8.1 Webhook

Si tu instalación utiliza un webhook, configura su URL desde Ajustes y verifica el comportamiento con un destino de prueba. Trata la URL como un secreto: puede incluir credenciales en la propia dirección. No la publiques en capturas, registros compartidos ni repositorios.

### 8.2 Correo SMTP

El correo es opcional y se configura mediante variables de entorno de Docker. Variables habituales:

| Variable | Función |
|---|---|
| `EMAIL_NOTIFICATIONS` | Interruptor principal del envío |
| `EMAIL_ONLY_ON_ISSUES` | Limita los avisos según la clasificación de incidencias |
| `SMTP_HOST` | Servidor SMTP |
| `SMTP_PORT` | Puerto SMTP; 465 suele usar TLS implícito |
| `SMTP_USE_TLS` | STARTTLS para puertos que lo requieran |
| `SMTP_USERNAME` | Usuario SMTP, si se necesita |
| `SMTP_PASSWORD` | Contraseña o contraseña de aplicación |
| `SMTP_FROM` | Remitente |
| `SMTP_TO` | Destinatarios separados por comas |

Ejemplo orientativo (reemplaza los valores y no incluyas credenciales reales en un repositorio):

```yaml
environment:
  EMAIL_NOTIFICATIONS: "true"
  EMAIL_ONLY_ON_ISSUES: "true"
  SMTP_HOST: "smtp.example.com"
  SMTP_PORT: "587"
  SMTP_USE_TLS: "true"
  SMTP_USERNAME: "alertas@example.com"
  SMTP_PASSWORD: "${DATASENTINEL_SMTP_PASSWORD}"
  SMTP_FROM: "alertas@example.com"
  SMTP_TO: "destinatario@example.com"
```

Configura los secretos con el mecanismo seguro de tu despliegue y recrea el contenedor si cambias el entorno. Usa **Enviar correo de prueba** en Ajustes. La prueba no evita el interruptor maestro `EMAIL_NOTIFICATIONS`; si falla, revisa la configuración SMTP y los registros.

En la versión documentada, los resúmenes por correo están implementados para el fin de los análisis de integridad y las ejecuciones de copia. La verificación independiente de copias registra sus resultados en la aplicación, pero no tiene confirmado un resumen SMTP propio. Los fallos de correo no deben interpretarse como prueba de que el análisis o la copia hayan fallado: consulta el estado de la tarea.

## 9. Seguridad y restauración

### 9.1 Medidas preventivas

- Monta los originales como solo lectura cuando sea posible y mantén el modo de solo lectura de la aplicación si se ajusta a tu uso.
- Limita los volúmenes montados a las carpetas necesarias.
- Protege la interfaz con controles de acceso y evita exponerla directamente a Internet.
- No guardes contraseñas, tokens ni URLs secretas en Git.
- Mantén copias independientes y prueba su recuperación.
- Actualiza DataSentinel solo después de revisar cambios y probar la versión en un entorno no crítico.

### 9.2 Restaurar un archivo

La restauración es una operación sensible. La aplicación comprueba la copia seleccionada y verifica el archivo temporal restaurado antes de sustituir el original; conserva el original previo en cuarentena cuando el flujo se completa correctamente. La operación puede estar bloqueada en modo de solo lectura.

Antes de restaurar:

1. Confirma la ruta exacta del archivo afectado.
2. Comprueba que la copia corresponde al archivo y que la verificación no informa de errores.
3. Asegúrate de que tienes otra copia independiente si el archivo es importante.
4. Ejecuta la restauración desde la interfaz y revisa el resultado.
5. Comprueba el archivo restaurado y el registro de la operación.

No borres manualmente la cuarentena hasta verificar el resultado y confirmar que no necesitas recuperar el original anterior. Si la restauración informa de un error, detén las acciones adicionales y revisa los registros.

### 9.3 Modo de solo lectura

El modo de solo lectura restringe operaciones que modifican archivos o ajustes sensibles. No es lo mismo que montar el origen con permisos `:ro`: ambas medidas se complementan. Si una acción aparece deshabilitada o devuelve un error de solo lectura, revisa el modo activo y los permisos del contenedor; no cambies permisos indiscriminadamente para forzarla.

## 10. Problemas habituales

**La interfaz no carga**
- Comprueba `docker compose ps`, el mapeo de puertos y los registros.
- Verifica que el puerto no esté ocupado y que el servidor sea accesible desde tu red.

**No aparece un catálogo o una operación no lo admite**
- Comprueba que la relación esté activa y que la ruta exista dentro del contenedor.
- Para copias y verificaciones, confirma que el catálogo tenga un destino configurado.
- Revisa permisos y exclusiones.

**La copia no se inicia o se omite**
- Confirma que las copias están habilitadas.
- Comprueba el espacio libre, los permisos de escritura y el destino.
- Revisa si el catálogo seleccionado sigue activo y si la tarea terminó con error o fue omitida.

**La verificación informa de archivos ausentes o CRC distintos**
- Comprueba que el destino esté montado y accesible.
- No sobrescribas el manifiesto ni vuelvas a copiar encima sin entender la causa.
- Repite la verificación cuando el almacenamiento esté estable y prueba la restauración de un archivo en un entorno seguro.

**No llega el correo**
- Comprueba `EMAIL_NOTIFICATIONS`, servidor, puerto, TLS, autenticación y destinatarios.
- Usa el correo de prueba y revisa los registros del contenedor.
- Comprueba la carpeta de spam y las restricciones del proveedor SMTP.

**Una tarea tarda mucho**
- Revisa el volumen de archivos, la carga del NAS y los registros de progreso.
- La primera lectura puede ser más lenta que las siguientes debido a la caché.
- Evita lanzar repetidamente la misma tarea antes de comprobar si ya está en la cola.

**Hay archivos que no aparecen en los resultados**
- Revisa las extensiones y carpetas excluidas.
- Confirma que el tipo de archivo esté contemplado por la operación.
- Comprueba que el origen y el catálogo apuntan al directorio esperado.

## 11. Lista de comprobación

Antes de confiar en DataSentinel para una biblioteca importante:

- [ ] Los volúmenes de origen, destino y datos persistentes están correctamente montados.
- [ ] El origen está protegido contra escritura cuando sea posible.
- [ ] Los catálogos y exclusiones reflejan los archivos que realmente quieres procesar.
- [ ] Una comprobación de integridad de prueba ha terminado y sus resultados se han revisado.
- [ ] Una copia de prueba ha finalizado sin incidencias pendientes.
- [ ] Una verificación de copia ha terminado y su informe se ha revisado.
- [ ] Se ha realizado una restauración de prueba y se ha inspeccionado el archivo resultante.
- [ ] Las tareas programadas usan la hora y los catálogos correctos.
- [ ] Las notificaciones se han probado si son necesarias.
- [ ] Hay una copia independiente y se sabe cómo recuperarla.

---

## Sobre esta guía

Esta guía describe el comportamiento confirmado de la versión de DataSentinel revisada al redactarla. La interfaz, las variables de entorno y las operaciones pueden cambiar entre versiones. Antes de publicar una versión de este manual junto con una imagen nueva, comprueba el README y las notas de esa versión y realiza pruebas en un entorno controlado.
