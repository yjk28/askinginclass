from flask import Flask, render_template, request, jsonify, session, send_file
from flask_socketio import SocketIO, emit, join_room, leave_room
import sqlite3, hashlib, uuid, csv, io
from datetime import datetime

app = Flask(__name__)
app.secret_key = 'silentq-secret-v4-2026'
socketio = SocketIO(app, cors_allowed_origins="*")

TEACHER_PASSWORD = "teacher1234"   # ← 공통 선생님 비밀번호
DB_PATH = "silentq.db"

# ════════════════════════════════════════
#  DB 초기화
# ════════════════════════════════════════

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            email         TEXT PRIMARY KEY,
            name          TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            created_at    TEXT DEFAULT (datetime('now','localtime'))
        );

        CREATE TABLE IF NOT EXISTS teachers (
            id            TEXT PRIMARY KEY,
            name          TEXT NOT NULL,
            subject       TEXT DEFAULT '',
            created_at    TEXT DEFAULT (datetime('now','localtime'))
        );

        CREATE TABLE IF NOT EXISTS sessions (
            id            TEXT PRIMARY KEY,
            teacher_id    TEXT NOT NULL,
            session_no    INTEGER NOT NULL,
            started_at    TEXT NOT NULL,
            ended_at      TEXT,
            total_sos     INTEGER DEFAULT 0,
            FOREIGN KEY (teacher_id) REFERENCES teachers(id)
        );

        CREATE TABLE IF NOT EXISTS questions (
            id             TEXT PRIMARY KEY,
            session_id     TEXT NOT NULL,
            teacher_id     TEXT NOT NULL,
            student_email  TEXT NOT NULL,
            anon_label     TEXT NOT NULL,
            text           TEXT NOT NULL,
            asked_at       TEXT NOT NULL,
            answered       INTEGER DEFAULT 0,
            answer         TEXT DEFAULT '',
            answered_at    TEXT DEFAULT '',
            FOREIGN KEY (session_id) REFERENCES sessions(id)
        );

        CREATE TABLE IF NOT EXISTS sos_events (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id    TEXT NOT NULL,
            teacher_id    TEXT NOT NULL,
            student_email TEXT NOT NULL,
            occurred_at   TEXT NOT NULL
        );
    """)
    conn.commit()
    conn.close()

init_db()

# ════════════════════════════════════════
#  메모리 — 선생님별 세션 상태
#  teacher_rooms[teacher_id] = {
#    session_id, session_no, sos_count,
#    anon_map: {email: "학생 N"}
#  }
# ════════════════════════════════════════

teacher_rooms = {}   # teacher_id → room state
sid_to_info   = {}   # socket_id → {email, teacher_id}

def get_or_create_room(teacher_id):
    """선생님 방이 없으면 새 세션 생성"""
    if teacher_id not in teacher_rooms:
        _start_session(teacher_id)
    return teacher_rooms[teacher_id]

def _start_session(teacher_id):
    conn = get_db()
    cnt  = conn.execute(
        "SELECT COUNT(*) AS c FROM sessions WHERE teacher_id=?", (teacher_id,)
    ).fetchone()['c']
    sid  = str(uuid.uuid4())
    no   = cnt + 1
    now  = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    conn.execute(
        "INSERT INTO sessions (id,teacher_id,session_no,started_at) VALUES (?,?,?,?)",
        (sid, teacher_id, no, now)
    )
    conn.commit()
    conn.close()
    teacher_rooms[teacher_id] = {
        'session_id':  sid,
        'session_no':  no,
        'sos_count':   0,
        'anon_map':    {}   # email → '학생 N'
    }

def get_anon_label(teacher_id, email):
    """이메일을 '학생 N' 라벨로 변환 (익명성 보장)"""
    room = teacher_rooms.get(teacher_id, {})
    amap = room.get('anon_map', {})
    if email not in amap:
        amap[email] = '학생 ' + str(len(amap) + 1)
    return amap[email]

# ════════════════════════════════════════
#  헬퍼
# ════════════════════════════════════════

def hash_pw(pw):
    return hashlib.sha256(pw.encode()).hexdigest()

def get_session_questions(session_id):
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM questions WHERE session_id=? ORDER BY asked_at DESC", (session_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_session_sos(session_id):
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM sos_events WHERE session_id=? ORDER BY occurred_at", (session_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_all_teachers():
    conn = get_db()
    rows = conn.execute("SELECT * FROM teachers ORDER BY created_at").fetchall()
    conn.close()
    return [dict(r) for r in rows]

# ════════════════════════════════════════
#  REST — 인증
# ════════════════════════════════════════

@app.route('/')
def index():
    return render_template('index.html')

# 학생 회원가입
@app.route('/register', methods=['POST'])
def register():
    d     = request.get_json()
    name  = d.get('name','').strip()
    email = d.get('email','').strip().lower()
    pw    = d.get('password','')
    if not name or not email or not pw:
        return jsonify({"ok": False, "msg": "모든 항목을 입력해주세요."})
    if len(pw) < 4:
        return jsonify({"ok": False, "msg": "비밀번호는 4자 이상이어야 해요."})
    conn = get_db()
    if conn.execute("SELECT email FROM users WHERE email=?", (email,)).fetchone():
        conn.close()
        return jsonify({"ok": False, "msg": "이미 사용 중인 이메일이에요."})
    conn.execute("INSERT INTO users (email,name,password_hash) VALUES (?,?,?)",
                 (email, name, hash_pw(pw)))
    conn.commit()
    conn.close()
    session['email'] = email
    session['name']  = name
    return jsonify({"ok": True, "name": name})

# 학생 로그인
@app.route('/login', methods=['POST'])
def login():
    d     = request.get_json()
    email = d.get('email','').strip().lower()
    pw    = d.get('password','')
    conn  = get_db()
    u     = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    conn.close()
    if not u or u['password_hash'] != hash_pw(pw):
        return jsonify({"ok": False, "msg": "이메일 또는 비밀번호가 틀렸어요."})
    session['email'] = email
    session['name']  = u['name']
    return jsonify({"ok": True, "name": u['name']})

@app.route('/logout', methods=['POST'])
def logout():
    session.clear()
    return jsonify({"ok": True})

# 선생님 공통 비번 확인
@app.route('/teacher-auth', methods=['POST'])
def teacher_auth():
    d = request.get_json()
    if d.get('password') == TEACHER_PASSWORD:
        teacher_id = 'teacher_' + str(uuid.uuid4())[:8]
        name = d.get('name', 'Unknown').strip()
        subject = d.get('subject', '').strip()
        
        # DB에 저장
        conn = get_db()
        conn.execute("INSERT INTO teachers (id,name,subject) VALUES (?,?,?)",
                     (teacher_id, name, subject))
        conn.commit()
        conn.close()
        
        session['teacher_id'] = teacher_id
        session['teacher_name'] = name
        return jsonify({"ok": True, "teacher_id": teacher_id, "name": name})
    return jsonify({"ok": False, "msg": "비밀번호가 틀렸어요."})

# ════════════════════════════════════════
#  REST — 선생님 대시보드 (읽기)
# ════════════════════════════════════════

@app.route('/teacher/<teacher_id>/info', methods=['GET'])
def teacher_info(teacher_id):
    conn = get_db()
    t = conn.execute("SELECT * FROM teachers WHERE id=?", (teacher_id,)).fetchone()
    conn.close()
    if not t:
        return jsonify({"ok": False})
    
    room = teacher_rooms.get(teacher_id, {})
    return jsonify({
        "ok": True,
        "name": t['name'],
        "subject": t['subject'],
        "session_no": room.get('session_no', 0),
        "sos_count": room.get('sos_count', 0)
    })

@app.route('/teacher/<teacher_id>/questions', methods=['GET'])
def teacher_questions(teacher_id):
    room = teacher_rooms.get(teacher_id, {})
    session_id = room.get('session_id')
    if not session_id:
        return jsonify({"ok": False, "questions": []})
    
    questions = get_session_questions(session_id)
    return jsonify({"ok": True, "questions": questions})

@app.route('/teacher/<teacher_id>/sos', methods=['GET'])
def teacher_sos(teacher_id):
    room = teacher_rooms.get(teacher_id, {})
    session_id = room.get('session_id')
    if not session_id:
        return jsonify({"ok": False, "sos": []})
    
    sos_list = get_session_sos(session_id)
    return jsonify({"ok": True, "sos": sos_list})

# ════════════════════════════════════════
#  REST — 학생 대시보드 (읽기)
# ════════════════════════════════════════

@app.route('/student/<email>/questions', methods=['GET'])
def student_questions(email):
    teacher_id = request.args.get('teacher_id', '')
    room = teacher_rooms.get(teacher_id, {})
    session_id = room.get('session_id')
    if not session_id:
        return jsonify({"ok": False, "questions": []})
    
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM questions WHERE session_id=? AND student_email=? ORDER BY asked_at DESC",
        (session_id, email)
    ).fetchall()
    conn.close()
    
    return jsonify({"ok": True, "questions": [dict(r) for r in rows]})

# ════════════════════════════════════════
#  CSV 다운로드
# ════════════════════════════════════════

@app.route('/teacher/<teacher_id>/download-csv', methods=['GET'])
def download_csv(teacher_id):
    room = teacher_rooms.get(teacher_id, {})
    session_id = room.get('session_id')
    if not session_id:
        return jsonify({"ok": False})
    
    questions = get_session_questions(session_id)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['익명 라벨', '질문', '답변', '시간'])
    for q in questions:
        writer.writerow([q['anon_label'], q['text'], q['answer'], q['asked_at']])
    
    output.seek(0)
    return send_file(
        io.BytesIO(output.getvalue().encode('utf-8')),
        mimetype='text/csv; charset=utf-8',
        as_attachment=True,
        download_name='silentq-export.csv'
    )

# ════════════════════════════════════════
#  PDF 리포트 생성 (인쇄용)
# ════════════════════════════════════════

@app.route('/teacher/<teacher_id>/report', methods=['GET'])
def teacher_report(teacher_id):
    room = teacher_rooms.get(teacher_id, {})
    if not room:
        return "Session not found", 404
    
    session_id = room.get('session_id')
    questions = get_session_questions(session_id)
    sos = get_session_sos(session_id)
    
    conn = get_db()
    t = conn.execute("SELECT * FROM teachers WHERE id=?", (teacher_id,)).fetchone()
    conn.close()
    
    teacher_name = t['name'] if t else 'Unknown'
    answered = [q for q in questions if q['answered']]
    unanswered = [q for q in questions if not q['answered']]
    now = datetime.now().strftime('%Y-%m-%d %H:%M')
    
    sos_html = ""
    for s in sos:
        sos_html += (
            '<div class="sos-row">'
            '<span class="sos-time">' + s['occurred_at'][11:16] + '</span>'
            '<div class="sos-bar-wrap"><div class="sos-bar" style="width:100%">SOS</div></div>'
            '</div>'
        )
    if not sos:
        sos_html = '<p class="no-data">이번 수업에는 SOS가 없었어요.</p>'
    
    q_html = ""
    for q in questions:
        status = '✓ 답변됨' if q['answered'] else '⏳ 미답변'
        badge_class = 'badge-done' if q['answered'] else 'badge-wait'
        q_html += (
            '<div class="qcard' + (' unanswered' if not q['answered'] else '') + '">'
            '<div class="qcard-top">'
            '<span class="qcard-who">' + q['anon_label'] + '</span>'
            '<span class="qcard-time">' + q['asked_at'][11:16] + ' <span class="badge ' + badge_class + '">' + status + '</span></span>'
            '</div>'
            '<div class="qcard-q">' + q['text'] + '</div>'
        )
        if q['answered']:
            q_html += '<div class="qcard-ans">' + q['answer'] + '</div>'
        q_html += '</div>'
    if not questions:
        q_html = '<p class="no-data">이번 수업에 질문이 없었어요.</p>'
    
    html = (
        '<!DOCTYPE html><html lang="ko"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">'
        '<title>Silent-Q 리포트</title>'
        '<style>'
        '* { margin:0; padding:0; box-sizing:border-box; }'
        'body { font-family:"Noto Sans KR",sans-serif; background:#f5f6fa; color:#1a1a2e; padding:40px 20px; }'
        '.wrap { max-width:800px; margin:0 auto; }'
        '.header { background:linear-gradient(135deg,#1a1a2e,#16213e); color:white; border-radius:16px; padding:32px; margin-bottom:28px; }'
        '.header h1 { font-size:26px; font-weight:900; margin-bottom:6px; }'
        '.header .sub { font-size:13px; color:rgba(255,255,255,.6); }'
        '.anon-note { background:#fff8e1; border:1px solid #ffd166; border-radius:10px; padding:12px 16px; font-size:12px; color:#b8860b; margin-bottom:24px; }'
        '.stats { display:grid; grid-template-columns:repeat(4,1fr); gap:12px; margin-bottom:28px; }'
        '.stat { background:white; border-radius:12px; padding:18px; text-align:center; box-shadow:0 2px 12px rgba(0,0,0,.06); }'
        '.stat .num { font-size:36px; font-weight:900; line-height:1; }'
        '.stat .lbl { font-size:11px; color:#888; margin-top:5px; }'
        '.stat.red .num { color:#ff4560; } .stat.blue .num { color:#4f8ef7; }'
        '.stat.green .num { color:#22d97a; } .stat.purple .num { color:#a78bfa; }'
        '.section { background:white; border-radius:12px; padding:24px; margin-bottom:20px; box-shadow:0 2px 12px rgba(0,0,0,.06); }'
        '.section h2 { font-size:15px; font-weight:700; margin-bottom:16px; padding-bottom:10px; border-bottom:2px solid #f0f0f0; }'
        '.sos-row { display:flex; align-items:center; gap:10px; margin-bottom:8px; font-size:13px; }'
        '.sos-time { width:52px; color:#666; font-family:monospace; }'
        '.sos-bar-wrap { flex:1; background:#f0f0f0; border-radius:999px; height:20px; overflow:hidden; }'
        '.sos-bar { height:100%; background:#ff4560; border-radius:999px; display:flex; align-items:center; padding-left:8px; color:white; font-size:11px; font-weight:700; }'
        '.qcard { border:1px solid #eee; border-radius:10px; padding:16px; margin-bottom:10px; border-left:4px solid #22d97a; }'
        '.qcard.unanswered { border-left-color:#e0e0e0; }'
        '.qcard-top { display:flex; justify-content:space-between; margin-bottom:8px; }'
        '.qcard-who { font-size:12px; font-weight:700; color:#6c63ff; }'
        '.qcard-time { font-size:11px; color:#aaa; font-family:monospace; }'
        '.qcard-q { font-size:14px; line-height:1.6; }'
        '.qcard-ans { margin-top:10px; background:#f0f6ff; border-radius:8px; padding:10px 12px; font-size:13px; color:#4f8ef7; line-height:1.6; }'
        '.qcard-ans::before { content:"💬 답변: "; font-weight:700; }'
        '.badge { font-size:10px; padding:2px 8px; border-radius:999px; margin-left:6px; }'
        '.badge-done { background:#e8fff3; color:#22d97a; border:1px solid #22d97a; }'
        '.badge-wait { background:#f5f5f5; color:#aaa; border:1px solid #ddd; }'
        '.no-data { color:#aaa; font-size:13px; text-align:center; padding:20px; }'
        '.print-note { text-align:center; color:#aaa; font-size:12px; margin-top:20px; }'
        '@media print { body { background:white; padding:20px; } .no-print { display:none; } }'
        '</style></head><body><div class="wrap">'
        '<div class="header">'
        '<h1>📊 Silent-Q 수업 리포트</h1>'
        '<p class="sub">' + teacher_name + ' 선생님 · 제 ' + str(room['session_no']) + '교시 · ' + now + '</p>'
        '</div>'
        '<div class="anon-note">🔒 이 리포트는 학생 실명을 포함하지 않습니다. 모든 학생은 익명 번호(학생 1, 학생 2...)로만 표시됩니다.</div>'
        '<div class="stats">'
        '<div class="stat red"><p class="num">'    + str(room['sos_count'])  + '</p><p class="lbl">총 SOS</p></div>'
        '<div class="stat blue"><p class="num">'   + str(len(questions))     + '</p><p class="lbl">총 질문</p></div>'
        '<div class="stat green"><p class="num">'  + str(len(answered))      + '</p><p class="lbl">답변 완료</p></div>'
        '<div class="stat purple"><p class="num">' + str(len(unanswered))    + '</p><p class="lbl">미답변</p></div>'
        '</div>'
        '<div class="section"><h2>🚨 SOS 발생 시간대</h2>' + sos_html + '</div>'
        '<div class="section"><h2>💬 전체 Q&A 내역</h2>'   + q_html   + '</div>'
        '<p class="print-note no-print">💡 PDF 저장: Cmd+P → PDF로 저장</p>'
        '</div>'
        '<script>window.onload=function(){setTimeout(function(){window.print();},800);};</script>'
        '</body></html>'
    )
    return html

# ════════════════════════════════════════
#  소켓 — 연결/해제
# ════════════════════════════════════════

@socketio.on('connect')
def on_connect():
    pass

@socketio.on('disconnect')
def on_disconnect():
    sid_to_info.pop(request.sid, None)

@socketio.on('register_student')
def register_student(data):
    email      = data.get('email')
    teacher_id = data.get('teacher_id')
    if email and teacher_id:
        sid_to_info[request.sid] = {'email': email, 'teacher_id': teacher_id}
        join_room('student_' + teacher_id)   # 선생님별 학생 룸
        join_room(email)                     # 개인 룸 (답변 수신용)

@socketio.on('register_teacher')
def register_teacher(data):
    teacher_id = data.get('teacher_id')
    if teacher_id:
        sid_to_info[request.sid] = {'teacher_id': teacher_id}
        join_room('teacher_' + teacher_id)

# ════════════════════════════════════════
#  소켓 — 학생 이벤트
# ════════════════════════════════════════

@socketio.on('sos_signal')
def handle_sos(data):
    email      = data.get('email','')
    teacher_id = data.get('teacher_id','')
    room       = get_or_create_room(teacher_id)
    room['sos_count'] += 1
    now        = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    conn = get_db()
    conn.execute(
        "INSERT INTO sos_events (session_id,teacher_id,student_email,occurred_at) VALUES (?,?,?,?)",
        (room['session_id'], teacher_id, email, now)
    )
    conn.execute("UPDATE sessions SET total_sos=? WHERE id=?", (room['sos_count'], room['session_id']))
    conn.commit()
    conn.close()

    conn2  = get_db()
    total  = max(conn2.execute("SELECT COUNT(*) AS c FROM users").fetchone()['c'], 1)
    conn2.close()
    rate   = round(room['sos_count'] / total * 100, 1)

    # 같은 선생님 방 전체에 브로드캐스트
    emit('sos_update', {'count': room['sos_count'], 'rate': rate, 'warning': rate >= 30},
         room='teacher_' + teacher_id)

@socketio.on('send_question')
def handle_question(data):
    email      = data.get('email','')
    teacher_id = data.get('teacher_id','')
    text       = data.get('text','').strip()[:300]
    if not text:
        return
    room  = get_or_create_room(teacher_id)
    label = get_anon_label(teacher_id, email)
    qid   = str(uuid.uuid4())
    now   = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    conn = get_db()
    conn.execute(
        "INSERT INTO questions (id,session_id,teacher_id,student_email,anon_label,text,asked_at) VALUES (?,?,?,?,?,?,?)",
        (qid, room['session_id'], teacher_id, email, label, text, now)
    )
    conn.commit()
    conn.close()

    q = {
        'id': qid, 'session_id': room['session_id'], 'teacher_id': teacher_id,
        'student_email': email, 'anon_label': label,
        'text': text, 'asked_at': now,
        'answered': 0, 'answer': '', 'answered_at': ''
    }
    emit('new_question', q, room='teacher_' + teacher_id)
    # 학생 본인 화면에도 전송 (내 질문 기록용)
    emit('my_question_sent', q, room=email)

# ════════════════════════════════════════
#  소켓 — 선생님 이벤트
# ════════════════════════════════════════

@socketio.on('answer_question')
def handle_answer(data):
    teacher_id = data.get('teacher_id','')
    qid        = data.get('id','')
    answer     = data.get('answer','').strip()
    now        = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    conn = get_db()
    q    = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    if not q:
        conn.close()
        return
    conn.execute("UPDATE questions SET answered=1,answer=?,answered_at=? WHERE id=?", (answer, now, qid))
    conn.commit()
    conn.close()

    emit('question_answered', {'id': qid, 'answer': answer, 'answer_time': now[11:16]},
         room='teacher_' + teacher_id)

    # 해당 학생 개인 룸으로 답변 전달
    emit('my_answer_received', {
        'question_id':   qid,
        'question_text': q['text'],
        'answer':        answer,
        'answer_time':   now[11:16]
    }, room=q['student_email'])

@socketio.on('delete_question')
def handle_delete(data):
    teacher_id = data.get('teacher_id','')
    qid        = data.get('id','')
    conn = get_db()
    conn.execute("DELETE FROM questions WHERE id=?", (qid,))
    conn.commit()
    conn.close()
    emit('question_deleted', {'id': qid}, room='teacher_' + teacher_id)

@socketio.on('reset_session')
def handle_reset(data):
    teacher_id = data.get('teacher_id','')
    room       = teacher_rooms.get(teacher_id)
    if room:
        conn = get_db()
        conn.execute("UPDATE sessions SET ended_at=?,total_sos=? WHERE id=?",
                     (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), room['sos_count'], room['session_id']))
        conn.commit()
        conn.close()
    _start_session(teacher_id)
    new_room = teacher_rooms[teacher_id]
    emit('full_reset', {'session_no': new_room['session_no']}, room='teacher_' + teacher_id)

if __name__ == '__main__':
    import os
    port = int(os.environ.get('PORT', 5001))
    socketio.run(app, debug=False, host='0.0.0.0', port=port)
