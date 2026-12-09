from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    session,
    abort,
    jsonify,
)
from flask_login import (
    LoginManager,
    UserMixin,
    login_user,
    logout_user,
    login_required,
    current_user,
)
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from bson.objectid import ObjectId
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from datetime import datetime, timedelta, timezone
from pymongo import ReturnDocument
import uuid
import os
import secrets

app = Flask(__name__)
app.secret_key = os.environ.get(
    "SECRET_KEY", "cinerenta-clave-secreta-cambiar-en-produccion"
)

# ======================
# Configuración Login
# ======================
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"
login_manager.login_message = "Inicia sesión para continuar"
login_manager.login_message_category = "warning"

# ======================
# Conexión a MongoDB
# ======================
mongo_uri = os.environ.get("MONGO_URI")
if not mongo_uri:
    if os.environ.get("RENDER"):
        raise RuntimeError("Configura MONGO_URI en Render.")
    mongo_uri = "mongodb://127.0.0.1:27017/"

cliente = MongoClient(mongo_uri, serverSelectionTimeoutMS=10000)
base_datos = cliente["cinerenta"]

peliculas = base_datos["peliculas"]
usuarios = base_datos["usuarios"]
pedidos = base_datos["pedidos"]
reservas = base_datos["reservas"]


# ======================
# Modelo de Usuario
# ======================
class Usuario(UserMixin):
    def __init__(self, usuario_data):
        self.id = str(usuario_data["_id"])
        self.nombre = usuario_data.get("nombre", "")
        self.email = usuario_data.get("email", "")
        self.rol = usuario_data.get("rol", "cliente")


@login_manager.user_loader
def load_user(user_id):
    try:
        data = usuarios.find_one({"_id": ObjectId(user_id)})
        if data:
            return Usuario(data)
    except Exception:
        return None
    return None


# ======================
# Decorador solo admin
# ======================
def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or current_user.rol != "admin":
            flash("Solo el administrador puede realizar esta acción", "danger")
            return redirect(url_for("inicio"))
        return f(*args, **kwargs)

    return decorated_function


# ======================
# Funciones auxiliares
# ======================
def buscar_pelicula(id_str):
    try:
        pelicula = peliculas.find_one({"_id": ObjectId(id_str)})
        if not pelicula:
            abort(404, description="Esta película ya no existe")
        return pelicula
    except Exception:
        abort(404, description="La clave de la película no es válida")


def leer_formulario_pelicula(datos=None):
    if datos is None:
        datos = request.form
    campos = ("nombre", "genero", "estado", "precio", "imagen", "descripcion", "anio")
    for c in campos:
        if c not in datos or not str(datos.get(c, "")).strip():
            abort(400, description=f"Completa el campo: {c}")
    try:
        precio = float(datos.get("precio"))
        anio = int(datos.get("anio"))
    except ValueError:
        abort(400, description="Precio y año deben ser números válidos")

    estado = datos.get("estado").strip()
    # CORREGIDO: Permitir los 3 estados
    if estado not in ["Disponible", "Reservado", "Alquilada"]:
        abort(400, description="Estado no válido")

    trailer = datos.get("trailer", "").strip()
    return {
        "nombre": datos.get("nombre").strip(),
        "genero": datos.get("genero").strip(),
        "estado": estado,
        "precio": precio,
        "imagen": datos.get("imagen").strip(),
        "descripcion": datos.get("descripcion").strip(),
        "anio": anio,
        "trailer": trailer,
    }


DURACION_RESERVA_MINUTOS = 5


def ahora_utc():
    return datetime.now(timezone.utc)


def obtener_reserva_id():
    if not session.get("reserva_id"):
        session["reserva_id"] = uuid.uuid4().hex
    return session["reserva_id"]


def liberar_reservas_vencidas():
    ahora = ahora_utc()
    peliculas.update_many(
        {"estado": "Reservado", "vence_en": {"$lte": ahora}},
        {
            "$set": {"estado": "Disponible"},
            "$unset": {"reserva_id": "", "vence_en": ""},
        },
    )


# ======================
# Rutas públicas
# ======================
@app.route("/")
def inicio():
    liberar_reservas_vencidas()
    lista = list(peliculas.find().sort("nombre", 1))
    return render_template("index.html", peliculas=lista)


@app.route("/pelicula/<id>")
def detalle_pelicula(id):
    pelicula = buscar_pelicula(id)
    return render_template("detalle.html", pelicula=pelicula)


@app.route("/ayuda")
def ayuda():
    return render_template("ayuda.html", fecha=datetime.now().strftime("%d/%m/%Y"))


@app.route("/offline")
def offline():
    return render_template("offline.html")


# ======================
# Autenticación
# ======================
@app.route("/registro", methods=["GET", "POST"])
def registro():
    if current_user.is_authenticated:
        return redirect(url_for("inicio"))

    if request.method == "POST":
        nombre = request.form.get("nombre", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not nombre or not email or not password:
            flash("Completa todos los campos", "danger")
            return redirect(url_for("registro"))

        if usuarios.find_one({"email": email}):
            flash("Ese correo ya está registrado", "warning")
            return redirect(url_for("registro"))

        usuarios.insert_one(
            {
                "nombre": nombre,
                "email": email,
                "password": generate_password_hash(password),
                "rol": "cliente",
                "creado": datetime.utcnow(),
            }
        )
        flash("Cuenta creada. Ya puedes iniciar sesión", "success")
        return redirect(url_for("login"))

    return render_template("registro.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("inicio"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        usuario = usuarios.find_one({"email": email})
        if usuario and check_password_hash(usuario["password"], password):
            login_user(Usuario(usuario))
            flash(f"Bienvenido, {usuario['nombre']}", "success")
            next_page = request.args.get("next")
            return redirect(next_page or url_for("inicio"))
        else:
            flash("Correo o contraseña incorrectos", "danger")

    return render_template("login.html")


@app.route("/logout")
@login_required
def logout():
    logout_user()
    flash("Sesión cerrada", "info")
    return redirect(url_for("inicio"))


# ======================
# CRUD de películas (solo admin)
# ======================
@app.route("/agregar", methods=["GET", "POST"])
@login_required
@admin_required
def agregar():
    if request.method == "POST":
        datos = leer_formulario_pelicula()
        peliculas.insert_one(datos)
        flash("Película agregada correctamente", "success")
        return redirect(url_for("inicio"))
    return render_template("agregar.html")


@app.route("/editar/<id>", methods=["GET", "POST"])
@login_required
@admin_required
def editar(id):
    pelicula = buscar_pelicula(id)
    if request.method == "POST":
        datos = leer_formulario_pelicula()
        peliculas.update_one({"_id": pelicula["_id"]}, {"$set": datos})
        flash("Película actualizada", "success")
        return redirect(url_for("inicio"))
    return render_template("editar.html", pelicula=pelicula)


@app.route("/eliminar/<id>", methods=["POST"])
@login_required
@admin_required
def eliminar(id):
    pelicula = buscar_pelicula(id)
    peliculas.delete_one({"_id": pelicula["_id"]})
    flash("Película eliminada", "info")
    return redirect(url_for("inicio"))


@app.route("/tablero")
@login_required
@admin_required
def tablero():
    total_pedidos = pedidos.count_documents({})
    activos = pedidos.count_documents({"estado_pase": "ACTIVO"})
    utilizados = pedidos.count_documents({"estado_pase": "UTILIZADO"})
    vencidos_cancelados = pedidos.count_documents(
        {"estado_pase": {"$in": ["VENCIDO", "CANCELADO"]}}
    )

    pipeline_mas_solicitada = [
        {"$unwind": "$items"},
        {"$group": {"_id": "$items.nombre", "total": {"$sum": 1}}},
        {"$sort": {"total": -1}},
        {"$limit": 1},
    ]
    top_pelicula = list(pedidos.aggregate(pipeline_mas_solicitada))
    mas_solicitada = top_pelicula[0] if top_pelicula else None

    ultimas_validaciones = list(
        pedidos.find({"utilizado_en": {"$ne": None}}).sort("utilizado_en", -1).limit(10)
    )

    return render_template(
        "tablero.html",
        total_pedidos=total_pedidos,
        activos=activos,
        utilizados=utilizados,
        vencidos_cancelados=vencidos_cancelados,
        mas_solicitada=mas_solicitada,
        ultimas_validaciones=ultimas_validaciones,
    )


@app.route("/api/validar", methods=["POST"])
@login_required
@admin_required
def api_validar():
    data = request.get_json(silent=True) or {}
    codigo = str(data.get("token") or data.get("folio") or "").strip()
    if "/pase/" in codigo:
        codigo = codigo.split("/pase/")[-1].strip()

    if not codigo:
        return jsonify({"ok": False, "motivo": "PASE NO ENCONTRADO"}), 404

    pedido = pedidos.find_one({"token_qr": codigo})
    if not pedido:
        pedido = pedidos.find_one({"folio_publico": codigo.upper()})

    if not pedido:
        return jsonify({"ok": False, "motivo": "PASE NO ENCONTRADO"}), 404

    ahora = ahora_utc()
    estado_actual = pedido.get("estado_pase")

    if estado_actual == "UTILIZADO":
        return (
            jsonify(
                {
                    "ok": False,
                    "motivo": "YA UTILIZADO",
                    "folio": pedido.get("folio_publico"),
                }
            ),
            409,
        )

    if estado_actual == "CANCELADO":
        return (
            jsonify(
                {
                    "ok": False,
                    "motivo": "CANCELADO",
                    "folio": pedido.get("folio_publico"),
                }
            ),
            400,
        )

    vence_en = pedido.get("vence_en")
    if vence_en and vence_en.tzinfo is None:
        vence_en = vence_en.replace(tzinfo=timezone.utc)

    if estado_actual == "VENCIDO" or (vence_en and vence_en < ahora):
        pedidos.update_one({"_id": pedido["_id"]}, {"$set": {"estado_pase": "VENCIDO"}})
        return (
            jsonify(
                {"ok": False, "motivo": "VENCIDO", "folio": pedido.get("folio_publico")}
            ),
            400,
        )

    if estado_actual == "ACTIVO":
        r = pedidos.update_one(
            {"_id": pedido["_id"], "estado_pase": "ACTIVO"},
            {
                "$set": {
                    "estado_pase": "UTILIZADO",
                    "utilizado_en": ahora,
                    "validado_por": current_user.email,
                }
            },
        )
        if r.modified_count == 0:
            return (
                jsonify(
                    {
                        "ok": False,
                        "motivo": "YA UTILIZADO",
                        "folio": pedido.get("folio_publico"),
                    }
                ),
                409,
            )

        return (
            jsonify(
                {
                    "ok": True,
                    "motivo": "ACEPTADO",
                    "folio": pedido.get("folio_publico"),
                    "estado_pase": "UTILIZADO",
                }
            ),
            200,
        )

    return jsonify({"ok": False, "motivo": "ESTADO DESCONOCIDO"}), 400


@app.route("/api/peliculas/<id>", methods=["GET", "PUT", "DELETE"])
def api_pelicula_detalle(id):
    try:
        oid = ObjectId(id)
    except Exception:
        return jsonify({"error": "ID inválido"}), 400

    p = peliculas.find_one({"_id": oid})
    if not p:
        return jsonify({"error": "No encontrada"}), 404

    if request.method == "GET":
        return jsonify(
            {
                "id": str(p["_id"]),
                "nombre": p.get("nombre"),
                "genero": p.get("genero"),
                "estado": p.get("estado"),
                "precio": p.get("precio"),
            }
        )

    if request.method == "PUT":
        datos = request.get_json(silent=True) or {}
        actualizacion = {}
        if "nombre" in datos:
            actualizacion["nombre"] = datos["nombre"]
        if "categoria" in datos:
            actualizacion["genero"] = datos["categoria"]
        elif "genero" in datos:
            actualizacion["genero"] = datos["genero"]
        if "estado" in datos and datos["estado"] in [
            "Disponible",
            "Reservado",
            "Alquilada",
        ]:
            actualizacion["estado"] = datos["estado"]
        if "precio" in datos:
            actualizacion["precio"] = float(datos["precio"])

        if actualizacion:
            peliculas.update_one({"_id": oid}, {"$set": actualizacion})
        actualizada = peliculas.find_one({"_id": oid})
        return jsonify(
            {"id": str(actualizada["_id"]), "nombre": actualizada.get("nombre")}
        )

    peliculas.delete_one({"_id": oid})
    return jsonify({"eliminado": True, "id": id})


# ======================
# Carrito
# ======================
@app.route("/carrito")
@login_required
def carrito():
    liberar_reservas_vencidas()
    carrito_ids = session.get("carrito", [])
    items = []
    total = 0
    for pid in carrito_ids:
        try:
            p = peliculas.find_one({"_id": ObjectId(pid)})
            if p:
                items.append(p)
                total += p.get("precio", 0)
        except Exception:
            continue
    return render_template("carrito.html", items=items, total=total)


@app.route("/carrito/agregar/<id>")
@login_required
def carrito_agregar(id):
    liberar_reservas_vencidas()
    pelicula = buscar_pelicula(id)

    if pelicula.get("estado") != "Disponible":
        flash("Otro usuario ya reservó esta película", "danger")
        print("DEBUG: Si debería salir el mensaje")
        return redirect(url_for("inicio"))

    rid = obtener_reserva_id()
    resultado = peliculas.update_one(
        {"_id": pelicula["_id"], "estado": "Disponible"},
        {
            "$set": {
                "estado": "Reservado",
                "reserva_id": rid,
                "vence_en": ahora_utc() + timedelta(minutes=DURACION_RESERVA_MINUTOS),
            }
        },
    )

    if resultado.modified_count == 0:
        flash("Otro usuario ya reservó esta película", "danger")
        return redirect(url_for("inicio"))

    carrito = session.get("carrito", [])
    if id not in carrito:
        carrito.append(id)
        session["carrito"] = carrito

    flash(f"Película reservada por {DURACION_RESERVA_MINUTOS} minutos", "success")
    return redirect(url_for("carrito"))


@app.route("/carrito/cancelar/<id>")
@login_required
def carrito_cancelar(id):
    pelicula = buscar_pelicula(id)
    rid = obtener_reserva_id()
    if pelicula.get("reserva_id") != rid:
        flash("No puedes cancelar esta reserva", "danger")
        return redirect(url_for("carrito"))
    peliculas.update_one(
        {"_id": pelicula["_id"]},
        {
            "$set": {"estado": "Disponible"},
            "$unset": {"reserva_id": "", "vence_en": ""},
        },
    )
    carrito = session.get("carrito", [])
    if id in carrito:
        carrito.remove(id)
        session["carrito"] = carrito
    flash("Reserva cancelada. La película vuelve a estar disponible", "info")
    return redirect(url_for("carrito"))


@app.route("/carrito/quitar/<id>")
@login_required
def carrito_quitar(id):
    pelicula = buscar_pelicula(id)
    rid = obtener_reserva_id()
    # CORREGIDO: Si la quitas, libérala
    if pelicula.get("reserva_id") == rid:
        peliculas.update_one(
            {"_id": pelicula["_id"]},
            {
                "$set": {"estado": "Disponible"},
                "$unset": {"reserva_id": "", "vence_en": ""},
            },
        )
    carrito = session.get("carrito", [])
    if id in carrito:
        carrito.remove(id)
        session["carrito"] = carrito
        flash("Película quitada del carrito", "info")
    return redirect(url_for("carrito"))


@app.route("/carrito/vaciar", methods=["GET", "POST"])
@login_required
def carrito_vaciar():
    rid = obtener_reserva_id()
    # CORREGIDO: Vaciar libera todas tus reservas
    peliculas.update_many(
        {"reserva_id": rid},
        {
            "$set": {"estado": "Disponible"},
            "$unset": {"reserva_id": "", "vence_en": ""},
        },
    )
    session.pop("carrito", None)
    flash("Carrito vaciado", "info")
    return redirect(url_for("carrito"))


# ======================
# Checkout (pago simulado)
# ======================
@app.route("/checkout", methods=["GET", "POST"])
@login_required
def checkout():
    liberar_reservas_vencidas()
    carrito_ids = session.get("carrito", [])
    if not carrito_ids:
        flash("El carrito está vacío", "warning")
        return redirect(url_for("carrito"))

    rid = obtener_reserva_id()

    if request.method == "GET":
        items = []
        total = 0.0
        for pid in carrito_ids:
            try:
                p = peliculas.find_one({"_id": ObjectId(pid)})
                # CORREGIDO: Buscar tus reservas, no Disponible
                if p and p.get("reserva_id") == rid:
                    items.append(p)
                    total += float(p.get("precio", 0))
            except Exception:
                continue
        return render_template("checkout.html", items=items, total=total)

    # POST
    nombre_cliente = request.form.get("nombre_cliente", "").strip()
    email_cliente = request.form.get("email_cliente", "").strip()
    tarjeta = request.form.get("tarjeta", "").strip()

    if not nombre_cliente or not email_cliente or not tarjeta:
        flash("Completa todos los datos de pago", "danger")
        return redirect(url_for("checkout"))

    items_pedido = []
    total = 0.0
    for pid in carrito_ids:
        try:
            p = peliculas.find_one({"_id": ObjectId(pid)})
            if p and p.get("reserva_id") == rid:
                items_pedido.append(
                    {
                        "pelicula_id": str(p["_id"]),
                        "nombre": p.get("nombre", ""),
                        "precio": float(p.get("precio", 0)),
                    }
                )
                total += float(p.get("precio", 0))
                peliculas.update_one(
                    {"_id": p["_id"]},
                    {
                        "$set": {"estado": "Alquilada"},
                        "$unset": {"reserva_id": "", "vence_en": ""},
                    },
                )
        except Exception:
            continue

    if not items_pedido:
        flash("Tus reservas vencieron, vuelve a agregarlas", "warning")
        return redirect(url_for("carrito"))

    folio = "CIN-" + secrets.token_hex(3).upper()
    token = secrets.token_hex(16)
    ahora = datetime.utcnow()

    pedido = {
        "usuario_id": current_user.id,
        "usuario_nombre": current_user.nombre,
        "cliente_nombre": nombre_cliente,
        "cliente_email": email_cliente,
        "tarjeta_ultimos4": tarjeta[-4:] if len(tarjeta) >= 4 else tarjeta,
        "items": items_pedido,
        "total": total,
        "estado": "Completado",
        "fecha": ahora,
        # Ticket / pase digital
        "folio_publico": folio,
        "token_qr": token,
        "estado_pase": "ACTIVO",
        "creado_en": ahora,
        "vence_en": ahora + timedelta(hours=48),
        "utilizado_en": None,
        "validado_por": None,
    }
    pedidos.insert_one(pedido)
    session.pop("carrito", None)

    flash("¡Pago realizado! Aquí está tu pase digital.", "success")
    return redirect(url_for("ver_pase", token=token))


@app.route("/mis-pedidos")
@login_required
def mis_pedidos():
    try:
        lista = list(pedidos.find({"usuario_id": current_user.id}).sort("fecha", -1))
    except Exception:
        lista = []
    return render_template("pedidos.html", pedidos=lista)


@app.route("/pase/<token>")
def ver_pase(token):
    pedido = pedidos.find_one({"token_qr": token})
    if not pedido:
        abort(404, description="Pase no encontrado")

    if pedido.get("estado_pase") == "ACTIVO" and pedido.get("vence_en"):
        if pedido["vence_en"] < datetime.utcnow():
            pedidos.update_one(
                {"_id": pedido["_id"]},
                {"$set": {"estado_pase": "VENCIDO"}},
            )
            pedido["estado_pase"] = "VENCIDO"

    return render_template("pase.html", pedido=pedido)


@app.route("/validar", methods=["GET", "POST"])
@login_required
@admin_required
def validar():
    resultado = None
    if request.method == "POST":
        token = request.form.get("token", "").strip()
        if "/pase/" in token:
            token = token.split("/pase/")[-1].strip()

        pedido = pedidos.find_one({"token_qr": token})
        if not pedido:
            pedido = pedidos.find_one({"folio_publico": token})

        if not pedido:
            resultado = {"ok": False, "motivo": "PASE NO ENCONTRADO", "color": "danger"}
        elif pedido.get("estado_pase") == "UTILIZADO":
            resultado = {
                "ok": False,
                "motivo": "YA UTILIZADO",
                "color": "danger",
                "pedido": pedido,
            }
        elif pedido.get("estado_pase") == "CANCELADO":
            resultado = {
                "ok": False,
                "motivo": "CANCELADO",
                "color": "danger",
                "pedido": pedido,
            }
        elif pedido.get("estado_pase") == "VENCIDO" or (
            pedido.get("vence_en") and pedido["vence_en"] < datetime.utcnow()
        ):
            pedidos.update_one(
                {"_id": pedido["_id"]}, {"$set": {"estado_pase": "VENCIDO"}}
            )
            pedido["estado_pase"] = "VENCIDO"
            resultado = {
                "ok": False,
                "motivo": "VENCIDO",
                "color": "warning",
                "pedido": pedido,
            }
        elif pedido.get("estado_pase") == "ACTIVO":
            r = pedidos.update_one(
                {"_id": pedido["_id"], "estado_pase": "ACTIVO"},
                {
                    "$set": {
                        "estado_pase": "UTILIZADO",
                        "utilizado_en": datetime.utcnow(),
                        "validado_por": current_user.email,
                    }
                },
            )
            if r.modified_count == 0:
                resultado = {
                    "ok": False,
                    "motivo": "YA UTILIZADO",
                    "color": "danger",
                    "pedido": pedido,
                }
            else:
                pedido = pedidos.find_one({"_id": pedido["_id"]})
                resultado = {
                    "ok": True,
                    "motivo": "ACEPTADO",
                    "color": "success",
                    "pedido": pedido,
                }
        else:
            resultado = {
                "ok": False,
                "motivo": "ESTADO DESCONOCIDO",
                "color": "secondary",
                "pedido": pedido,
            }

    return render_template("validar.html", resultado=resultado)


# ======================
# API
# ======================
@app.route("/api/peliculas", methods=["GET", "POST"])
def api_peliculas():
    if request.method == "GET":
        lista = peliculas.find().sort("nombre", 1)
        resultado = []
        for p in lista:
            resultado.append(
                {
                    "id": str(p["_id"]),
                    "nombre": p.get("nombre"),
                    "genero": p.get("genero"),
                    "estado": p.get("estado"),
                    "precio": p.get("precio"),
                    "imagen": p.get("imagen"),
                    "anio": p.get("anio"),
                    "trailer": p.get("trailer", ""),
                }
            )
        return jsonify(resultado)

    # POST - ESTO ES LO QUE TE FALTABA
    datos = request.get_json()
    nuevo = {
        "nombre": datos.get("nombre"),
        "genero": datos.get("categoria", "Drama"),
        "estado": datos.get("estado", "Disponible"),
        "precio": 65.0,
        "imagen": "https://via.placeholder.com/300",
    }
    res = peliculas.insert_one(nuevo)
    return jsonify({"id": str(res.inserted_id), "nombre": nuevo["nombre"]}), 201


# ======================
# Manejo de errores
# ======================
@app.errorhandler(PyMongoError)
def error_mongo(error):
    mensaje = "No fue posible conectar con la base de datos."
    if request.path.startswith("/api/"):
        return jsonify({"error": mensaje}), 503
    return render_template("error.html", mensaje=mensaje), 503


@app.errorhandler(400)
@app.errorhandler(404)
@app.errorhandler(405)
def error_peticion(error):
    if request.path.startswith("/api/"):
        return jsonify({"error": getattr(error, "description", str(error))}), error.code
    return (
        render_template(
            "error.html", mensaje=getattr(error, "description", str(error))
        ),
        error.code,
    )


@app.route("/probar-mensaje")
def probar_mensaje():
    flash("Otro usuario ya reservó esta película", "danger")
    return redirect(url_for("inicio"))


# ======================
# Arranque
# ======================
if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
