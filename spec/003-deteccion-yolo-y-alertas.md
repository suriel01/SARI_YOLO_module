# SPEC-003: Detección YOLO26n, PTZ y Alertas con Snapshot

- **ID**: `SPEC-003`
- **Título**: Percepción YOLO Edge, Tracking PTZ, Servidor de Snapshots y Emisión de Alertas MQTT
- **Estado**: `Implementado`
- **Módulo**: `Módulo Ojos (camara_ptz.py / Docker container modulo_ojo)`
- **Última Actualización**: 2026-09-14

---

## 1. Propósito
Especificar el flujo de inferencia acelerada por GPU, el seguimiento PTZ Hikvision, la exposición HTTP de evidencia visual en vivo y el esquema unificado de alertas MQTT hacia el Módulo Cerebro.

---

## 2. Inferencia y Tracking PTZ
- **Modelo**: Ultralytics YOLO26n compilado a motor TensorRT FP16 (`model_cache/yolo26n.engine`).
- **Clase Objetivo**: `person` (ID 0).
- **Seguimiento de objetos**: tracker de Ultralytics (`TRACKER=bytetrack` por defecto, `botsort` u `off`). Cada persona recibe un `track_id` estable mientras el tracker la mantiene. El tracker se reinicia cuando la cámara empieza un movimiento que el propio nodo ordena (pan, tilt o zoom) o cuando el stream RTSP se reabre. Los movimientos externos (patrullas o presets de la cámara, su interfaz web, otro cliente ISAPI) no se detectan. Mientras no haya un reinicio, el seguimiento PTZ prefiere el `track_id` que ya sigue antes que una persona nueva más cercana al centro; cada reinicio libera ese bloqueo.
- **Frecuencia Inferencia**: ~25-35 FPS en NVIDIA Jetson Orin Nano.
- **Frecuencia Comandos PTZ**: 25 Hz (`cooldown = 0.04s`), `deadzone = 0.08` horizontal/vertical.
- **Persistencia de Detección**: Requiere detección sostenida de al menos 5.0 segundos continuos para calificar como evento de intrusión (evitando falsos positivos transitorios).

---

## 3. Interfaces HTTP Locales (Puerto 8080)

Todas las rutas exigen el token `EYES_STREAM_TOKEN` (mín. 16 caracteres) en la cabecera `X-SARI-Stream-Token` o en `?token=`, comparado en tiempo constante; sin token → `401`. No se envían cabeceras CORS. Bind configurable con `STREAM_BIND`/`STREAM_PORT`. El `stream_url` registrado en el Cerebro debe incluir `?token=` para que su bot de Telegram pueda pedir `/snapshot`.

### 3.1 Endpoint `/snapshot`
- **Método**: `GET`
- **Respuesta**: Fotograma JPEG actual capturado en el hilo de procesamiento.
- **Cabecera**: `Content-Type: image/jpeg`
- **Uso**: Consumido por el Agente SARI Cerebro bajo demanda o integraciones de telemetría visual.

### 3.2 Endpoint `/mjpeg` (alias `/video_feed`, `/stream`)
- **Método**: `GET`
- **Respuesta**: Stream de video MJPEG (`multipart/x-mixed-replace; boundary=frame`) con bounding boxes y retícula PTZ superpuesta.

---

## 4. Contrato de Alertas MQTT

- **Canal principal**: `POST CEREBRO_HTTP_EVENT_URL` (`/api/alerts/event`, puerto 7000) con cabecera `X-SARI-Node-Key: $SARI_NODE_KEY`. Sin IPs de respaldo codificadas y sin seguir redirecciones.
- **Fallback**: `sari/nodes/{NODE_ID}/alerts`, QoS `1` (solo si REST falla; el Cerebro toma el nodo del tópico).
- **Entrega**: cola persistente en disco con reintentos y fallback Telegram (SPEC-004).
- **Esquema de Payload** (un único snapshot; el Cerebro decide la sirena):
  ```json
  {
    "node_id": "Jetson-PTZ_1",
    "module_name": "Jetson-PTZ_1",
    "camara_id": "PTZ_1",
    "event_type": "intrusion",
    "severity": "high",
    "reason": "persona_mas_de_5s",
    "message": "intrusion (persona_mas_de_5s) for 6.0s at 85% confidence",
    "confidence": 0.85,
    "duration": 6.0,
    "timestamp": 1763000000.0,
    "snapshot": "<JPEG_BASE64>"
  }
  ```
- **Reglas de zona** (§5.3.1): también llegan como `event_type: "intrusion"`, con `reason` igual a la regla y estos campos extra (el Cerebro ignora los que no conoce):
  ```json
  {"rule": "loitering", "zone_id": "patio", "track_id": 4, "dwell_s": 12.0, "direction": null}
  ```
  `rule` es `zone_entry` | `line_crossing` | `loitering`; `direction` (`a_to_b` | `b_to_a`) solo en cruces de línea; `dwell_s` solo en merodeo.
- **Sabotaje**: `event_type: "tamper"` con `reason` = `rtsp_loss` | `black_frame` | `frozen_frame` | `occluded` (máx. una vez por minuto por motivo).

---

## 5. Control Dinámico y Operación Manual desde SARI Cerebro

### 5.1 Interruptor de Seguimiento de Humanos (Tracking Toggle)
- **Tópico de Entrada**: `sari/nodes/{NODE_ID}/tracking`
- **QoS**: `1`
- **Esquema de Payload**:
  ```json
  {
    "enabled": false
  }
  ```
- **Comportamiento**:
  - El nodo arranca con el seguimiento automático **apagado**. La cámara no se mueve sola salvo que el propietario lo habilite con `PTZ_AUTO_TRACKING_ALLOWED=true` en el entorno del nodo.
  - `enabled: true` — Con `PTZ_AUTO_TRACKING_ALLOWED=true`, activa el bucle automático de seguimiento continuo y centrado en la persona detectada por YOLO. Se ignora (y se registra) si el permiso está apagado o si el mensaje es retenido (`retain`): un mensaje retenido nunca mueve la cámara.
  - `enabled: false` — Pausa inmediatamente el seguimiento PTZ y detiene los motores. La cámara mantiene la posición fija actual o la seleccionada manualmente por el operador táctico, manteniendo la inferencia YOLO y streaming activos.

### 5.2 Comandos de Movimiento Manual PTZ (D-Pad / Click & Drag / Zoom)
- **Tópico de Entrada**: `sari/nodes/{NODE_ID}/ptz`
- **QoS**: `0`
- **Esquemas Aceptados**:
  - **D-Pad / Acciones Fijas**:
    ```json
    {
      "action": "up" | "down" | "left" | "right" | "center" | "stop" | "zoom_in" | "zoom_out"
    }
    ```
  - **Modo Proporcional / Click & Drag / Joystick**:
    ```json
    {
      "action": "drag",
      "pan_delta": 45,
      "tilt_delta": -20,
      "zoom_delta": 0
    }
    ```
- **Comportamiento**:
  - Los pulsos de D-Pad o deltas aplican movimiento con velocidad ajustada y auto-detención tras ventana de 0.35s de inactividad para evitar desbordes de ángulo.
  - `stop` detiene inmediatamente cualquier movimiento en curso.
  - Validación: acción desconocida, deltas no numéricos o fuera de ±1000 rechazan el mensaje completo; los deltas se recortan a la velocidad de la cámara (±100).

### 5.3 Configuración en Vivo de Parámetros
- **Tópico de Entrada**: `sari/nodes/{NODE_ID}/config`
- **QoS**: `1`
- **Esquema Aceptado**:
  ```json
  {
    "ptz_tracking": false,
    "confidence_threshold": 0.65
  }
  ```
- **Acción**: Permite ajustar en caliente el umbral de confianza YOLO (`confidence_threshold` o `yolo_confidence`) o pausar tracking sin reiniciar el contenedor.
- **Validación**: el umbral debe estar en `0.25–0.9`; los flags de tracking deben ser booleanos reales. Un campo inválido rechaza el mensaje completo. Solo `ptz_tracking` controla el seguimiento; el alias antiguo `active` se ignora en ambos sentidos (se registra una advertencia). Activar el seguimiento por `config` sigue las mismas reglas que el tópico `tracking`.

#### 5.3.1 Zonas y líneas por cámara
- `config` puede traer `zones` (lista, máx. 16) y `config_version` (entero ≥ 0). El tamaño máximo de un mensaje `config` es 32 KB; los demás tópicos siguen en 4 KB.
- Coordenadas normalizadas `0..1` sobre la imagen (x a la derecha, y hacia abajo). Una persona se ubica en el centro inferior de su caja (donde pisa).
  ```json
  {
    "config_version": 7,
    "zones": [
      {"id": "puerta", "kind": "polygon", "points": [[0.2,0.2],[0.8,0.2],[0.8,0.8],[0.2,0.8]], "dwell_s": 10},
      {"id": "barda", "kind": "line", "points": [[0,0.5],[1,0.5]], "direction": "a_to_b", "enabled": true}
    ]
  }
  ```
- Reglas de validación:
  - `id` en minúsculas `[a-z0-9_-]`, de 1 a 32 caracteres y único.
  - `kind` es `polygon` (de 3 a 32 puntos, con área) o `line` (exactamente 2 puntos distintos).
  - `dwell_s` va de 1 a 3600 s y solo aplica a polígonos.
  - `direction` es `any`, `a_to_b` o `b_to_a`, y solo aplica a líneas.
  - `enabled` es booleano.
  - Una zona inválida rechaza el mensaje completo y la configuración anterior queda intacta.
  - Las claves desconocidas dentro de una zona se ignoran.
- `zones` reemplaza el conjunto completo de una sola vez; `[]` las borra todas.
- Un `config` retenido sí aplica las zonas, porque no mueven la cámara.
- **Reglas por persona** (requieren el tracker; una persona sin `track_id` no dispara reglas):
  - **Polígono sin `dwell_s`** — `zone_entry` cuando una persona entra, o aparece dentro.
  - **Polígono con `dwell_s`** — `loitering` cuando la persona lleva `dwell_s` segundos seguidos dentro. Salir reinicia la cuenta, y este tipo de polígono no genera `zone_entry`.
  - **Línea** — `line_crossing` cuando la persona pasa de un lado al otro dentro del tramo del segmento.
    - El lado A queda a la derecha de la flecha que va del punto 1 al punto 2, vista en pantalla.
    - `a_to_b` significa que la persona pasó del lado A al lado B.
    - Una franja de 1 % alrededor de la línea absorbe el temblor de la caja.
  - **Repetición** — cada combinación de persona, zona, regla (y dirección, en las líneas) dispara como máximo una vez cada 30 s. Ese límite se conserva aunque la persona baje un momento del umbral de confianza.
  - **Olvido de personas** — una persona que no se ve durante 3 s se olvida (con confianza bajo el umbral también cuenta como no vista). El merodeo vuelve a contar desde cero en ese caso.
  - **Zonas sin tracker** — con `TRACKER=off` las zonas se guardan pero no se aplican: sigue la regla de 5 s de cuadro completo y se registra una advertencia.
  - **Cambio de zonas** — recibir un conjunto de zonas distinto reinicia todas las reglas y el conteo de 5 s, para que una zona redibujada no convierta a una persona quieta en un cruce.
- **Cámara en movimiento**: las zonas están dibujadas para una vista fija. Mientras la cámara se mueve (pan, tilt o zoom), y durante 2 s después de detenerse, las reglas quedan suspendidas y se olvidan las personas. El video muestra `ZONES PAUSED (camera moving)`. Decisión del propietario: suspenderlas al moverse.
- **Regla de 5 s de cuadro completo** (`persona_mas_de_5s`): solo se aplica mientras la cámara no tenga zonas habilitadas, o cuando el tracker está apagado. Con zonas activas, solo las reglas de zona generan alertas. Consecuencia: si además el seguimiento automático está habilitado y moviendo la cámara, no se generan alertas de persona mientras se mueve.
