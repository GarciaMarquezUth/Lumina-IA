from flask import Flask, render_template, request, jsonify, redirect, session, url_for
from openai import OpenAI
from dotenv import load_dotenv
import mysql.connector
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
import os
import PyPDF2
import base64  # Necesario para codificar la imagen

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "clave_secreta_123")

# --- CONFIGURACIÓN DE ARCHIVOS ---
UPLOAD_FOLDER = 'static/uploads'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'pdf'}
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

if not os.path.exists(UPLOAD_FOLDER):
    os.makedirs(UPLOAD_FOLDER)

client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

# --- FUNCIONES DE APOYO ---
def get_db_connection():
    return mysql.connector.connect(
        host=os.getenv("DB_HOST"),
        port=os.getenv("DB_PORT", 17086),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME", "chatbot"),
        ssl_disabled=False
    )

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def extraer_texto_pdf(ruta_archivo):
    """Extrae el contenido de texto de un archivo PDF."""
    texto = ""
    try:
        with open(ruta_archivo, 'rb') as f:
            lector = PyPDF2.PdfReader(f)
            for pagina in lector.pages:
                extracted = pagina.extract_text()
                if extracted:
                    texto += extracted
    except Exception as e:
        print(f"Error leyendo PDF: {e}")
    return texto

# --- RUTAS DE NAVEGACIÓN Y CHAT ---

@app.route("/")
def index():
    if "user" not in session:
        return render_template("index.html", 
                               user=None, 
                               user_data=None, 
                               mis_chats=[], 
                               historial=[],
                               chat_actual=None)

    user_name = session.get("user")
    con = get_db_connection()
    cur = con.cursor(dictionary=True)
    
    try:
        cur.execute("SELECT * FROM usuarios WHERE usuario=%s", (user_name,))
        user_data = cur.fetchone()

        if not user_data:
            session.clear()
            return redirect(url_for("login"))

        cur.execute("SELECT * FROM chats WHERE user_id = %s AND oculto = 0 ORDER BY fecha_creacion DESC", (user_data['id'],))
        mis_chats = cur.fetchall()

        if not mis_chats:
            cur.execute("INSERT INTO chats (user_id, titulo) VALUES (%s, 'Nueva conversación')", (user_data['id'],))
            con.commit()
            return redirect(url_for("index"))

        chat_id = mis_chats[0]['id']
        cur.execute("SELECT * FROM mensajes WHERE chat_id = %s ORDER BY fecha ASC", (chat_id,))
        historial = cur.fetchall()

        return render_template("index.html", 
                               user=user_name, 
                               user_data=user_data, 
                               mis_chats=mis_chats, 
                               historial=historial,
                               chat_actual=chat_id)
    finally:
        cur.close()
        con.close()

@app.route("/chat/<int:chat_id>")
def cargar_chat(chat_id):
    if "user" not in session:
        return redirect(url_for("login"))

    user_name = session.get("user")
    con = get_db_connection()
    cur = con.cursor(dictionary=True)
    
    try:
        cur.execute("SELECT * FROM usuarios WHERE usuario=%s", (user_name,))
        user_data = cur.fetchone()

        cur.execute("SELECT * FROM chats WHERE id = %s AND user_id = %s", (chat_id, user_data['id']))
        chat_valido = cur.fetchone()

        if not chat_valido:
            return redirect(url_for("index"))

        cur.execute("SELECT * FROM chats WHERE user_id = %s AND oculto = 0 ORDER BY fecha_creacion DESC", (user_data['id'],))
        mis_chats = cur.fetchall()

        cur.execute("SELECT * FROM mensajes WHERE chat_id = %s ORDER BY fecha ASC", (chat_id,))
        historial = cur.fetchall()

        return render_template("index.html", 
                               user=user_name, 
                               user_data=user_data, 
                               mis_chats=mis_chats, 
                               historial=historial,
                               chat_actual=chat_id)
    finally:
        cur.close()
        con.close()

@app.route("/nuevo_chat")
def nuevo_chat():
    if "user" not in session:
        return redirect(url_for("login"))
    
    con = get_db_connection()
    cur = con.cursor(dictionary=True)
    try:
        cur.execute("SELECT id FROM usuarios WHERE usuario=%s", (session["user"],))
        user_id = cur.fetchone()['id']
        cur.execute("INSERT INTO chats (user_id, titulo) VALUES (%s, 'Nueva conversación')", (user_id,))
        con.commit()
        return redirect(url_for("index"))
    finally:
        cur.close()
        con.close()

@app.route("/message", methods=["POST"])
def message():
    user_msg = request.form.get("message")
    chat_id = request.form.get("chat_id")
    file_pdf = request.files.get("file")      # Archivo PDF
    image_file = request.files.get("image")  # Archivo de imagen 📸

    # Validación de entrada
    if not user_msg:
        data = request.get_json(silent=True)
        if data:
            user_msg = data.get("message")
            chat_id = data.get("chat_id")

    if not user_msg and not image_file:
        return jsonify({"response": "Mensaje o imagen faltante"}), 400

    contexto_archivo = ""
    # --- PROCESAR PDF ---
    if file_pdf and allowed_file(file_pdf.filename):
        filename = secure_filename(file_pdf.filename)
        ruta = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        file_pdf.save(ruta)
        if filename.endswith('.pdf'):
            texto_pdf = extraer_texto_pdf(ruta)
            contexto_archivo = f"\n\n[Contenido del PDF]:\n{texto_pdf}"

    # --- CONSTRUIR CONTENIDO PARA IA ---
    # Usamos lista de contenidos para soportar texto + imagen (Multimodal)
    msg_content = [{"type": "text", "text": (user_msg or "Analiza esta imagen") + contexto_archivo}]

    if image_file and allowed_file(image_file.filename):
        # Leer imagen y convertir a base64
        base64_image = base64.b64encode(image_file.read()).decode('utf-8')
        msg_content.append({
            "type": "image_url",
            "image_url": {
                "url": f"data:image/jpeg;base64,{base64_image}"
            }
        })

    try:
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": "Eres un asistente escolar experto. Si recibes imágenes, descríbelas o resuelve lo que se pida en ellas."},
                {"role": "user", "content": msg_content}
            ]
        )
        bot_msg = response.choices[0].message.content

        # Guardar en Base de Datos
        if "user" in session and chat_id:
            con = get_db_connection()
            cur = con.cursor(dictionary=True)
            try:
                # Guardamos el texto del usuario y la respuesta del bot
                cur.execute("INSERT INTO mensajes (chat_id, rol, contenido) VALUES (%s, 'usuario', %s)", (chat_id, user_msg or "Imagen enviada"))
                cur.execute("INSERT INTO mensajes (chat_id, rol, contenido) VALUES (%s, 'bot', %s)", (chat_id, bot_msg))
                
                cur.execute("SELECT titulo FROM chats WHERE id = %s", (chat_id,))
                chat_info = cur.fetchone()
                
                if chat_info and chat_info['titulo'] == 'Nueva conversación':
                    res_titulo = client.chat.completions.create(
                        model="gpt-4o-mini",
                        messages=[
                            {"role": "system", "content": "Resume el mensaje en un título de máximo 3 palabras. Sin comillas."},
                            {"role": "user", "content": user_msg or "Análisis de imagen"}
                        ]
                    )
                    nuevo_titulo = res_titulo.choices[0].message.content.strip()
                    cur.execute("UPDATE chats SET titulo = %s WHERE id = %s", (nuevo_titulo, chat_id))
                
                con.commit()
            finally:
                cur.close()
                con.close()

        return jsonify({"response": bot_msg})

    except Exception as e:
        print(f"Error: {e}")
        return jsonify({"response": "Error procesando tu mensaje."}), 500

@app.route("/eliminar_chat/<int:chat_id>", methods=["POST"])
def eliminar_chat(chat_id):
    if "user" not in session: return jsonify({"error": "No autorizado"}), 401
    
    con = get_db_connection()
    cur = con.cursor()
    try:
        cur.execute("DELETE FROM mensajes WHERE chat_id = %s", (chat_id,))
        cur.execute("DELETE FROM chats WHERE id = %s AND user_id = (SELECT id FROM usuarios WHERE usuario = %s)", 
                    (chat_id, session["user"]))
        con.commit()
        return jsonify({"success": True})
    finally:
        cur.close()
        con.close()

@app.route("/ocultar_chat/<int:chat_id>", methods=["POST"])
def ocultar_chat(chat_id):
    if "user" not in session: return jsonify({"error": "No autorizado"}), 401
    
    con = get_db_connection()
    cur = con.cursor()
    try:
        cur.execute("UPDATE chats SET oculto = 1 WHERE id = %s AND user_id = (SELECT id FROM usuarios WHERE usuario = %s)", 
                    (chat_id, session["user"]))
        con.commit()
        return jsonify({"success": True})
    finally:
        cur.close()
        con.close()

@app.route("/perfil", methods=["GET", "POST"])
def perfil():
    if "user" not in session:
        return redirect(url_for("login"))

    con = get_db_connection()
    cur = con.cursor(dictionary=True)

    try:
        if request.method == "POST":
            sobre_mi = request.form.get("sobre_mi")
            tema = request.form.get("tema")
            file = request.files.get("foto")
            
            nombre_foto = None
            if file and allowed_file(file.filename):
                filename = secure_filename(f"{session['user']}_{file.filename}")
                file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
                nombre_foto = filename

            if nombre_foto:
                cur.execute("UPDATE usuarios SET sobre_mi=%s, tema=%s, foto=%s WHERE usuario=%s",
                           (sobre_mi, tema, nombre_foto, session["user"]))
            else:
                cur.execute("UPDATE usuarios SET sobre_mi=%s, tema=%s WHERE usuario=%s",
                           (sobre_mi, tema, session["user"]))
            
            con.commit()
            return redirect(url_for("perfil"))

        cur.execute("SELECT * FROM usuarios WHERE usuario=%s", (session["user"],))
        user_data = cur.fetchone()
        return render_template("perfil.html", user_data=user_data)
        
    finally:
        cur.close()
        con.close()

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        usuario = request.form.get("usuario")
        password = request.form.get("password")
        
        con = get_db_connection()
        cur = con.cursor(dictionary=True)
        cur.execute("SELECT * FROM usuarios WHERE usuario=%s", (usuario,))
        user = cur.fetchone()
        cur.close()
        con.close()
        
        if user and check_password_hash(user['password'], password):
            session["user"] = usuario
            return redirect(url_for("index"))
        
        return render_template("login.html", error="Usuario o contraseña incorrectos")
    
    return render_template("login.html")

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        usuario = request.form.get("usuario")
        raw_password = request.form.get("password")

        if not usuario or not raw_password:
            return render_template("register.html", error="Todos los campos son obligatorios")

        password_hashed = generate_password_hash(raw_password)
        
        con = get_db_connection()
        cur = con.cursor()
        try:
            cur.execute("INSERT INTO usuarios (usuario, password, tema) VALUES (%s, %s, %s)", 
                       (usuario, password_hashed, 'light'))
            con.commit()
            return redirect(url_for("login"))
        except mysql.connector.IntegrityError:
            return render_template("register.html", error="El nombre de usuario ya existe")
        finally:
            cur.close()
            con.close()
            
    return render_template("register.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

if __name__ == "__main__":
    app.run(debug=True)