# Fase 3 — Autenticación con Identity Platform

Documento técnico de la fase 3. Las decisiones aprobadas están en
`docs/01-alcance.md` (§8.9 a §8.12) y en `CLAUDE.md` §5. Lo marcado como
**[POR VERIFICAR]** no se ha comprobado contra la documentación oficial ni con
pruebas y no debe darse por cierto. Lo marcado **[VERIFICADO EN EL CÓDIGO]** se
comprobó leyendo el código de `firebase-admin` 7.8.0 instalado y con pruebas
locales.

> **No está listo para producción.** Faltan MFA obligatorio (C5), sesiones
> revocables con inactividad de 15 minutos (C6) y auditoría (C7).

## 1. Flujo de una petición (`AUTH_MODE=identity_platform`)

```
Authorization: Bearer <ID token>
  → extraer_token_bearer        (app/core/seguridad.py)          un único encabezado, gramática b64token, ≤ 8 KB
  → verificar_token             (app/core/seguridad.py)          delega en el verificador seleccionado por create_app
      └ VerificadorIdentityPlatform.verificar  (app/core/identity_platform.py)
          ├ sin FIREBASE_AUTH_EMULATOR_HOST (en cada petición)
          ├ firebase_admin.auth.verify_id_token(check_revoked=False, clock_skew_seconds=5)
          └ auth_time presente y no futuro; sin tenant
  → resolver_actor(uid)         (app/services/autorizacion.py)   usuario activo + rol + sede en PostgreSQL
  → Actor                       (mismas reglas PN-02, C1 y D1–D5 que en modo dev)
```

- `X-Usuario-Uid` solo interviene en `AUTH_MODE=dev`.
- Resultados: token rechazado → 401 `invalid_token`; fallo del proveedor de
  certificados, emulador detectado tras el arranque u otro fallo interno → 503
  `AUTENTICACION_NO_DISPONIBLE`. Ningún token ni mensaje del SDK llega a la
  respuesta ni a los registros (las excepciones se descartan con `from None`).

## 2. Selección del verificador (`create_app`)

| Situación | Resultado |
|---|---|
| `AUTH_MODE=dev` | Sin verificador; uno inyectado se rechaza |
| `identity_platform` sin inyección | Se construye `VerificadorIdentityPlatform(GCP_PROJECT_ID)` con ADC. Si falla (sin ADC, sin proyecto, emulador configurado) la API **no arranca** |
| Inyección de una instancia de `VerificadorIdentityPlatform` (clase exacta) | Se acepta en cualquier entorno si su proyecto coincide con `GCP_PROJECT_ID` y no hay emulador configurado |
| Subclase de `VerificadorIdentityPlatform` | Rechazada |
| Objeto arbitrario (aunque declare `es_simulado = False`) | Rechazado en todos los entornos |
| Simulador (`es_simulado = True`, solo en `tests/`) | Solo con `ENVIRONMENT=test` y sin variables de Cloud Run |

Con esto queda resuelta la limitación registrada en C3: `es_simulado = False`
ya no basta para que un objeto se acepte como verificador.

## 3. Verificador real (`VerificadorIdentityPlatform`)

### 3.1 Inicialización

- `firebase_admin.initialize_app(credentials.ApplicationDefault(),
  options={"projectId": GCP_PROJECT_ID, "httpTimeout": 10}, name=<único>)`:
  app con nombre propio (no usa la app por defecto del SDK).
- Las ADC se resuelven al construir (`get_credential()`) para fallar cerrado.
  En Cloud Run provienen de la cuenta de servicio del servicio; en local, de
  `gcloud auth application-default login`. **No se usan archivos de clave.**
- Nota: la verificación de tokens no usa las credenciales (solo descarga
  certificados públicos); exigirlas al arrancar es una decisión de fallo
  cerrado y anticipa su uso en el servicio de administración de identidades.
  Sin credenciales locales, `google.auth.default()` puede intentar el servidor
  de metadatos de GCE antes de fallar **[POR VERIFICAR: tiempo de espera]**.

### 3.2 Comprobaciones

| Elemento | Quién lo comprueba |
|---|---|
| `kid` presente, `alg` = RS256 (rechaza `none`, HS256, RS512…) | SDK **[VERIFICADO EN EL CÓDIGO]** |
| Firma con los certificados de `securetoken@system.gserviceaccount.com` (caché según Cache-Control) | SDK (`google.oauth2.id_token.verify_token`) **[VERIFICADO EN EL CÓDIGO]** |
| `aud` = proyecto; `iss` = `https://securetoken.google.com/<proyecto>`; no es un custom token | SDK **[VERIFICADO EN EL CÓDIGO]** |
| `sub` cadena no vacía ≤ 128 | SDK; además `IdentidadVerificada` rechaza espacios en los extremos |
| `iat` no futuro, `exp` no vencido (tolerancia 5 s) | SDK (`google.auth.jwt`) **[VERIFICADO EN EL CÓDIGO]** |
| `auth_time` presente, numérico y no futuro | **Verificador propio** (el SDK no lo comprueba) |
| Sin `firebase.tenant` | **Verificador propio** (el proyecto no usa tenants) |
| Sin emulador | **Verificador propio**, al construir y antes de cada verificación |

### 3.3 Emulador de Authentication

Con `FIREBASE_AUTH_EMULATOR_HOST` definido, `verify_id_token` **acepta el
contenido del token sin verificar la firma** **[VERIFICADO EN EL CÓDIGO y con
una prueba]**. Por eso el verificador real lo rechaza en cualquier entorno
(también definido pero vacío), al construir y en cada petición. El SDK vuelve a
leer la variable en cada llamada; entre la comprobación propia y la del SDK
queda una ventana mínima que solo explotaría quien ya pudiera modificar el
entorno del proceso.

### 3.4 Revocación (provisional)

`check_revoked=False`: no se consulta Identity Platform en cada petición. Un
token emitido sigue siendo criptográficamente válido hasta su `exp` (una hora
**[POR VERIFICAR]**) aunque se revoquen los refresh tokens o se deshabilite el
usuario en Identity Platform. Mitigación actual: `usuario.activo` en PostgreSQL
se comprueba en cada petición. **La revocación efectiva se completa en C6** con
sesiones en el servidor (revocables, inactividad de 15 minutos).

## 4. Dependencias

- `firebase-admin==7.8.0` (requirements.txt). Exige `httpx[http2]==0.28.1`, por
  lo que `requirements-dev.txt` pasó de `httpx==0.29.0` a `0.28.1` (dentro del
  rango que declara Starlette, `>=0.27,<0.29`). Aprobado por el equipo.
- Arrastra, entre otros, `google-auth`, `google-api-core[grpc]`,
  `google-cloud-firestore`, `google-cloud-storage`, `PyJWT[crypto]` y
  `cryptography`. Aumentan el tamaño de la imagen; Firestore y Storage no se
  usan.

## 5. Pruebas (sin red ni GCP)

`tests/test_verificador_identity_platform.py`:

- Claves RSA y certificado X.509 generados en la prueba; tokens firmados con
  PyJWT; verificación con el SDK oficial completo.
- Solo se sustituye la descarga HTTP de certificados
  (`firebase_admin._token_gen.CertificateFetchRequest.__call__`, interfaz
  privada del SDK: revisar al actualizar `firebase-admin`) y
  `google.auth.default` (ADC simuladas).
- Cubre: token válido, firma ajena, `kid` desconocido o ausente, `alg` none,
  HS256 con el certificado como secreto, RS512, contenido alterado, tokens
  malformados, `exp` vencido, `aud`/`iss` de otro proyecto, `sub` inválido,
  `iat`/`auth_time` futuros, tenant, custom token, fallo de certificados (503),
  emulador al construir y tras el arranque, ausencia de ADC o proyecto, y la
  selección del verificador en `create_app`.

## 6. Pendientes para C5 y C6

- **C5 (MFA TOTP):** el verificador ya expone `firebase.sign_in_second_factor`
  en `IdentidadVerificada.segundo_factor`, pero **no lo exige**. Confirmar el
  valor exacto para TOTP (`"totp"`) y si Identity Platform lo incluye en todos
  los tokens tras el segundo factor **[POR VERIFICAR]**.
- **C6 (sesiones):** el ID token no se puede acortar a 15 minutos
  **[POR VERIFICAR]**; se requiere una sesión en el servidor (migración nueva).
  `autenticado_en` (`auth_time`) permitirá exigir un inicio de sesión reciente.
- Documentación del esquema Bearer en OpenAPI (C8).
