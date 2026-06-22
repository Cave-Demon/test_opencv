import cv2 as cv
import os
import numpy as np
import time
import threading
import serial
import re

# ===================== 核心配置 =====================
SAVE_PASSWORD = "123456"
TIMEOUT = 10
# 获取脚本所在目录，确保路径稳定
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FACE_PATH = os.path.join(BASE_DIR, "face_dataset")
TRAINER_PATH = os.path.join(BASE_DIR, "trainer")
SEND_COOLDOWN = 1          # 缩短为 1 秒，提高上报频率
RECOGNITION_COOLDOWN = 3  # 新增：识别成功后的冷却时间
NAME_DISPLAY_TIME = 1     # 新增：识别成功后名字显示时长（秒）
TEMP_THRESHOLD = 37.3     # 与 STM32 保持一致 37.3

# ===================== 串口配置 =====================
SERIAL_PORT = "COM16"
SERIAL_BAUDRATE = 115200
SERIAL_TIMEOUT = 1.0

# 串口全局变量
serial_port = None
serial_connected = False
RECONNECT_INTERVAL_OK = 5
RECONNECT_INTERVAL_FAIL = 1
lock = threading.Lock()

# 全局变量
input_state = 0
start_time = 0
input_text = ""
last_face_rect = None
name_map = {}
# 使用优化的LBPH参数
recognizer = cv.face.LBPHFaceRecognizer_create(
    radius=2,
    neighbors=16,
    grid_x=8,
    grid_y=8,
    threshold=100.0
)

temperature = 0.0
is_camera_active = False  # 新增：低功耗标志，仅在 STM32 触发时启动识别
is_high_temp_alarm = False # 新增：高温报警标志
last_trigger_time = 0      # 记录最后一次触发时间

current_user_name = "Unknown"  # 新增：记录当前识别到的用户名
is_face_recognized = False
has_sent_high_temp = False
has_sent_open_door = False
last_send_time = 0
last_recognition_time = 0  # 新增：记录上一次成功识别的时间戳
last_recognized_name = ""  # 新增：记录最后一次识别成功的人名用于显示

# 分类器
face_cascade = cv.CascadeClassifier(cv.data.haarcascades + 'haarcascade_frontalface_alt2.xml')
eye_cascade = cv.CascadeClassifier(cv.data.haarcascades + 'haarcascade_eye_tree_eyeglasses.xml')

if face_cascade.empty():
    print("Error: Could not load face cascade.")
if eye_cascade.empty():
    print("Error: Could not load eye cascade.")


# ===================== 删除人脸 =====================
def delete_face(username):
    user_dir = os.path.join(FACE_PATH, username)
    if not os.path.exists(user_dir):
        print(f"用户 {username} 不存在")
        return False
    
    import shutil
    try:
        shutil.rmtree(user_dir)
        train_face_model()
        load_name_mapping()
        print(f"用户 {username} 删除成功")
        return True
    except Exception as e:
        print(f"删除失败: {e}")
        return False


# ===================== 串口线程 =====================
def serial_receive_thread():
    global temperature, serial_connected, has_sent_high_temp, has_sent_open_door, serial_port, last_send_time, current_user_name
    global is_camera_active, is_high_temp_alarm, last_trigger_time
    buffer = b""
    while True:
        if not serial_connected:
            time.sleep(0.1)
            continue
        try:
            if serial_port.in_waiting > 0:
                data = serial_port.read(serial_port.in_waiting)
                buffer += data
                if b"\n" in buffer or b"\r" in buffer:
                    lines = buffer.decode('utf-8', errors='ignore').splitlines()
                    if not (buffer.endswith(b"\n") or buffer.endswith(b"\r")):
                        buffer = lines.pop().encode('utf-8')
                    else:
                        buffer = b""

                    for rx_str in lines:
                        rx_str = rx_str.strip()
                        if not rx_str: continue
                        
                        print(f"收到原始报文：{rx_str}")
                        
                        # 1. 处理启动识别指令 (低功耗逻辑)
                        if "CMD:START_REC" in rx_str:
                            is_camera_active = True
                            last_trigger_time = time.time()
                            print("🚀 收到 STM32 触发：启动人脸识别")
                        
                        # 2. 处理高温报警
                        elif "STATUS:HIGH_TEMP" in rx_str:
                            is_high_temp_alarm = True
                            print("⚠️ 收到 STM32 报警：检测到人员发烧！")
                        
                        # 3. 处理温度数值
                        elif "TEMP:" in rx_str:
                            match = re.search(r"TEMP:([-+]?\d*\.\d+|\d+)", rx_str)
                            if match:
                                try:
                                    temperature = float(match.group(1))
                                    
                                    # 核心逻辑：如果温度再次降到 30℃ 以下，且不处于录入模式，立即进入低功耗模式
                                    if temperature < 30.0 and input_state == 0:
                                        if is_camera_active:
                                            is_camera_active = False
                                            print(f"📉 温度下降 ({temperature}℃)，自动关闭摄像头进入低功耗模式")
                                            
                                    # 如果温度恢复正常，清除报警
                                    if temperature < TEMP_THRESHOLD:
                                        is_high_temp_alarm = False
                                except ValueError:
                                    pass
            
            time.sleep(0.05)
        except Exception as e:
            print(f"❌ 串口断开:{e}")
            serial_connected = False
            # 优化：断开时不重置温度为 0，保留最后一次有效值
            has_sent_open_door = False
            has_sent_high_temp = False
            last_send_time = 0
            break


# ===================== 串口操作 =====================
def open_serial():
    global serial_port, serial_connected
    with lock:
        if serial_connected:
            return True
    try:
        if serial_port is not None:
            try:
                serial_port.close()
            except:
                pass
        serial_port = serial.Serial(port=SERIAL_PORT, baudrate=SERIAL_BAUDRATE, timeout=SERIAL_TIMEOUT)
        with lock:
            serial_connected = True
        print(f"✅ 串口连接成功：{SERIAL_PORT}")
        threading.Thread(target=serial_receive_thread, daemon=True).start()
        return True
    except Exception:
        with lock:
            serial_connected = False
        return False


# ===================== 串口自动重连线程 =====================
def serial_reconnect_thread():
    global serial_port, serial_connected
    receive_thread_started = False
    while True:
        if not serial_connected:
            try:
                serial_port = serial.Serial(SERIAL_PORT, SERIAL_BAUDRATE, timeout=SERIAL_TIMEOUT)
                serial_connected = True
                receive_thread_started = False # 重连后需要重新开启接收线程
                print(f"✅ 串口 {SERIAL_PORT} 连接成功")
            except Exception as e:
                # print(f"❌ 串口连接失败: {e}")
                time.sleep(RECONNECT_INTERVAL_FAIL)
        else:
            # 确保接收线程只启动一次
            if not receive_thread_started:
                threading.Thread(target=serial_receive_thread, daemon=True).start()
                receive_thread_started = True
            
            if not serial_port.is_open:
                serial_connected = False
            time.sleep(RECONNECT_INTERVAL_OK)


# ===================== 人脸基础功能 =====================
def load_name_mapping():
    name_map.clear()
    if os.path.exists(FACE_PATH):
        # 扫描子文件夹，每个文件夹代表一个用户
        # 使用稳定的字母排序确保ID映射始终一致
        dirs = sorted([d for d in os.listdir(FACE_PATH) if os.path.isdir(os.path.join(FACE_PATH, d))], key=str.lower)
        for id_num, uname in enumerate(dirs):
            name_map[id_num] = uname


def is_name_exist(username):
    user_dir = os.path.join(FACE_PATH, username)
    return os.path.exists(user_dir) and os.path.isdir(user_dir)


def train_face_model():
    faces, ids = [], []
    load_name_mapping()
    if not os.path.exists(FACE_PATH):
        return
    
    # 统一尺寸
    target_size = (200, 200)
    
    # 遍历每个用户的文件夹
    for id_num, uname in name_map.items():
        user_dir = os.path.join(FACE_PATH, uname)
        for img_name in os.listdir(user_dir):
            if img_name.endswith(".jpg"):
                img_path = os.path.join(user_dir, img_name)
                img = cv.imread(img_path, 0)
                if img is not None:
                    # 统一尺寸和预处理
                    img = cv.resize(img, target_size)
                    img = cv.equalizeHist(img)
                    faces.append(img)
                    ids.append(id_num)
                    
    if len(faces) > 0:
        if not os.path.exists(TRAINER_PATH):
            os.makedirs(TRAINER_PATH)
        # 使用优化的LBPH参数
        recognizer = cv.face.LBPHFaceRecognizer_create(
            radius=2,
            neighbors=16,
            grid_x=8,
            grid_y=8,
            threshold=100.0
        )
        recognizer.train(faces, np.array(ids))
        recognizer.save(os.path.join(TRAINER_PATH, "trainer.yml"))
        # 重新读取模型，确保内存状态最新
        recognizer.read(os.path.join(TRAINER_PATH, "trainer.yml"))
        print(f"训练完成！共 {len(faces)} 张图片，统一尺寸 {target_size}")
    else:
        model_file = os.path.join(TRAINER_PATH, "trainer.yml")
        if os.path.exists(model_file):
            os.remove(model_file)


# ===================== 界面与交互 =====================
def draw_ui(img):
    global input_state, start_time, input_text, is_camera_active, is_high_temp_alarm
    # 界面绘制
    if input_state == 0:
        cv.putText(img, "S=Save D=Delete", (20, 40), cv.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 0), 2)
    elif input_state == 1:
        cv.putText(img, "Password:", (20, 40), cv.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 0), 2)
        cv.putText(img, "*" * len(input_text), (20, 80), cv.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 0), 2)
    elif input_state == 2:
        cv.putText(img, "Input Name:", (20, 40), cv.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 0), 2)
        cv.putText(img, input_text, (20, 80), cv.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 0), 2)
    elif input_state == 3:
        cv.putText(img, "Del Password:", (20, 40), cv.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
        cv.putText(img, "*" * len(input_text), (20, 80), cv.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 255), 2)
    elif input_state == 4:
        cv.putText(img, "Del Name:", (20, 40), cv.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
        cv.putText(img, input_text, (20, 80), cv.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 255), 2)
    
    # 状态显示
    with lock:
        conn_ok = serial_connected
    
    # 功耗模式显示
    mode_str = "ACTIVE" if is_camera_active else "SLEEP"
    mode_color = (0, 255, 0) if is_camera_active else (100, 100, 100)
    cv.putText(img, f"Mode: {mode_str}", (450, 40), cv.FONT_HERSHEY_SIMPLEX, 0.8, mode_color, 2)

    cv.putText(img, f"Temp:{temperature:.1f}C", (20, 120), cv.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 0), 2)
    cv.putText(img, "Serial:Connected" if conn_ok else "Serial:Disconnected", (20, 200), cv.FONT_HERSHEY_SIMPLEX, 0.8,
               (0, 255, 0) if conn_ok else (0, 0, 255), 2)
    
    # 高温警报显示
    if is_high_temp_alarm:
        cv.putText(img, "!!! FEVER DETECTED !!!", (150, 250), cv.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 3)
        cv.putText(img, "HIGH TEMP", (20, 160), cv.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 2)
    else:
        cv.putText(img, "TEMP NORMAL", (20, 160), cv.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 0), 2)
    
    return img


def process_frame(img):
    global input_state, last_face_rect, is_face_recognized, has_sent_open_door, has_sent_high_temp, start_time, current_user_name, last_recognition_time, last_recognized_name
    global is_camera_active, last_trigger_time
    
    # 由于主循环已经处理了 SLEEP 模式下的摄像头关闭，这里只需处理活跃状态下的逻辑
    # 触发超时逻辑：10秒内无再次触发则回到低功耗模式
    if is_camera_active and (time.time() - last_trigger_time > 10) and input_state == 0:
        is_camera_active = False
        print("💤 无人靠近，进入低功耗模式 (关闭摄像头)")

    gray = cv.cvtColor(img, cv.COLOR_BGR2GRAY)
    # 统一检测人脸 (参数优化：更灵敏)
    faces = face_cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=3, minSize=(50, 50))
    model_file = os.path.join(TRAINER_PATH, "trainer.yml")
    
    is_face_recognized = False
    current_user_name = "Unknown" # 默认重置为未知

    # 输入超时处理
    if input_state != 0 and time.time() - start_time > TIMEOUT:
        input_state = 0
        print("输入超时，自动退出")

    if len(faces) == 1:
        x, y, w, h = faces[0]
        # 只要检测到人脸，就重置触发时间，延长 ACTIVE 状态
        last_trigger_time = time.time()
        
        face_roi = gray[y:y + h, x:x + w]
        face_roi = cv.equalizeHist(face_roi)

        # 恢复眼睛检测逻辑
        eyes = eye_cascade.detectMultiScale(face_roi, scaleFactor=1.1, minNeighbors=5, minSize=(20, 20))
        
        # 绘制人脸框
        if len(eyes) > 0:
            last_face_rect = (x, y, w, h) # 只有检测到眼睛才认为这是一个“高质量”的人脸位置，允许录入
            # 检测到眼睛，显示绿框（代表有效检测）
            cv.rectangle(img, (x, y), (x + w, y + h), (0, 255, 0), 2)
            
            # 如果处于输入状态，只绘制不识别
            if input_state != 0:
                pass 
            # 如果处于识别冷却期
            elif time.time() - last_recognition_time < RECOGNITION_COOLDOWN:
                elapsed = time.time() - last_recognition_time
                if elapsed < NAME_DISPLAY_TIME:
                    # 第1秒内：持续显示刚才识别到的人名
                    cv.rectangle(img, (x, y), (x + w, y + h), (255, 0, 0), 2)
                    cv.putText(img, f"Hi, {last_recognized_name}!", (x, y - 10), cv.FONT_HERSHEY_SIMPLEX, 0.8, (255, 0, 0), 2)
                else:
                    # 剩余2秒：显示等待倒计时
                    wait_time = int(RECOGNITION_COOLDOWN - elapsed) + 1
                    cv.putText(img, f"Wait {wait_time}s...", (x, y - 10), cv.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
                    cv.rectangle(img, (x, y), (x + w, y + h), (0, 255, 255), 2)
            else:
                # 只有检测到眼睛时才进行识别
                if os.path.exists(model_file):
                    try:
                        # 统一尺寸，与训练时保持一致
                        face_roi = cv.resize(face_roi, (200, 200))
                        pid, conf = recognizer.predict(face_roi)
                        # 调整置信度阈值到 100，提高识别成功率
                        if pid in name_map and conf < 100:
                            un = name_map[pid]
                            current_user_name = un # 记录识别到的名字
                            cv.rectangle(img, (x, y), (x + w, y + h), (255, 0, 0), 2) # 识别成功用蓝框
                            cv.putText(img, f"{un} ({int(conf)})", (x, y - 10), cv.FONT_HERSHEY_SIMPLEX, 0.8, (255, 0, 0), 2)
                            is_face_recognized = True
                            last_recognition_time = time.time() # 记录识别成功的时间
                            last_recognized_name = un           # 记录识别到的人名用于显示
                        else:
                            cv.rectangle(img, (x, y), (x + w, y + h), (0, 0, 255), 2) # 未知人脸用红框
                            cv.putText(img, "Unknown", (x, y - 10), cv.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
                    except Exception as e:
                        print(f"识别出错: {e}")
        else:
            # 未检测到眼睛，不绘制任何内容，仅更新状态
            last_face_rect = None  # 未检测到眼睛时不更新/清除位置，防止误录入
            is_face_recognized = False
    else:
        last_face_rect = None
        is_face_recognized = False
        has_sent_open_door = False # 人脸离开重置发送标志
        if len(faces) == 0:
            if input_state == 0:
                cv.putText(img, "No Face", (20, 80), cv.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 2)
        else:
            cv.putText(img, "Multi Faces", (20, 80), cv.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 2)

    img = draw_ui(img)
    return img


# ===================== 主程序 =====================
if __name__ == "__main__":
    threading.Thread(target=serial_reconnect_thread, daemon=True).start()
    for p in [FACE_PATH, TRAINER_PATH]:
        if not os.path.exists(p):
            os.makedirs(p)
    load_name_mapping()
    md = os.path.join(TRAINER_PATH, "trainer.yml")
    if os.path.exists(md):
        recognizer.read(md)
    cap = cv.VideoCapture(0, cv.CAP_DSHOW)
    cap.set(cv.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv.CAP_PROP_FRAME_HEIGHT, 480)

    while True:
        # 核心逻辑：如果处于 SLEEP 模式且不是在录入人脸，则不读取摄像头，实现彻底低功耗
        if not is_camera_active and input_state == 0:
            # 创建一个黑屏背景
            black_frame = np.zeros((480, 640, 3), dtype=np.uint8)
            black_frame = draw_ui(black_frame)
            cv.putText(black_frame, "POWER SAVING: CAMERA OFF", (120, 240), cv.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 2)
            cv.imshow("Face Access", black_frame)
            # 在 SLEEP 模式下，如果用户按下 's' 或 'd'，强制唤醒摄像头
            key_sleep = cv.waitKey(100) & 0xFF
            if key_sleep == ord('q'): break
            if key_sleep == ord('s') or key_sleep == ord('d'):
                is_camera_active = True # 临时唤醒以支持手动操作
                last_trigger_time = time.time()
            
            # 如果之前有打开摄像头，则释放它
            if cap is not None and cap.isOpened():
                cap.release()
                cap = None
            continue
        
        # 激活模式或录入模式下，确保摄像头已打开
        if cap is None or not cap.isOpened():
            cap = cv.VideoCapture(0, cv.CAP_DSHOW)
            cap.set(cv.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv.CAP_PROP_FRAME_HEIGHT, 480)

        ret, frame = cap.read()
        if not ret: 
            time.sleep(0.1)
            continue
        
        frame = cv.flip(frame, 1)
        frame = process_frame(frame)
        
        current_time = time.time()
        # 精简发送逻辑
        if is_face_recognized and (current_time - last_send_time >= SEND_COOLDOWN) and (temperature > 20.0):
            if serial_port and serial_port.is_open:
                suffix = "high" if temperature > TEMP_THRESHOLD else ""
                send_str = f"NAME:{current_user_name},TEMP:{temperature:.1f}{suffix}\n"
                serial_port.write(send_str.encode('utf-8'))
                last_send_time = current_time
        
        cv.imshow("Face Access", frame)
        key = cv.waitKey(1) & 0xFF
        if key == ord('q'): break

        # 录入人脸
        if key == ord('s') and input_state == 0 and last_face_rect is not None:
            input_state = 1
            start_time = time.time()
            input_text = ""
        # 删除人脸
        elif key == ord('d') and input_state == 0:
            input_state = 3
            start_time = time.time()
            input_text = ""

        # 输入逻辑
        elif input_state in (1, 2, 3, 4):
            if key == 13:
                if input_state == 1:
                    input_state = 2 if input_text == SAVE_PASSWORD else 0
                    input_text = ""
                    start_time = time.time()
                elif input_state == 2:
                    if input_text.strip() and not is_name_exist(input_text) and last_face_rect is not None:
                        # 优化：为每个用户创建专属文件夹，一次录入 10 张样本
                        user_dir = os.path.join(FACE_PATH, input_text.strip())
                        if not os.path.exists(user_dir):
                            os.makedirs(user_dir)
                            
                        print(f"正在为用户 {input_text} 采集样本至文件夹 {user_dir}...")
                        count = 0
                        while count < 10:
                            ret_val, sample_frame = cap.read()
                            if not ret_val: break
                            sample_frame = cv.flip(sample_frame, 1)
                            sample_gray = cv.cvtColor(sample_frame, cv.COLOR_BGR2GRAY)
                            sample_faces = face_cascade.detectMultiScale(sample_gray, 1.1, 5)
                            for (sx, sy, sw, sh) in sample_faces:
                                count += 1
                                roi = cv.equalizeHist(sample_gray[sy:sy+sh, sx:sx+sw])
                                cv.imwrite(f"{user_dir}/{count}.jpg", roi)
                                cv.putText(frame, f"Saving {count}/10", (sx, sy-10), cv.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2)
                                cv.rectangle(frame, (sx, sy), (sx+sw, sy+sh), (0, 255, 0), 2)
                                cv.imshow("Face Access", frame)
                                cv.waitKey(100)
                        
                        train_face_model()
                        print(f"用户 {input_text} 录入成功 (10 样本已保存至专属文件夹)")
                    else:
                        print("录入取消：名字为空、用户已存在或人脸丢失")
                    input_state = 0
                elif input_state == 3:
                    input_state = 4 if input_text == SAVE_PASSWORD else 0
                    input_text = ""
                    start_time = time.time()
                elif input_state == 4:
                    delete_face(input_text.strip())
                    input_state = 0
            elif key == 8:
                input_text = input_text[:-1]
            elif 32 <= key <= 126:
                input_text += chr(key)

    cap.release()
    cv.destroyAllWindows()
    if serial_port:
        try:
            serial_port.close()
        except:
            pass