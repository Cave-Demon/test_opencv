import os
import sys
import cv2 as cv
import numpy as np

# 获取脚本所在目录
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FACE_PATH = os.path.join(BASE_DIR, "face_dataset")
TRAINER_PATH = os.path.join(BASE_DIR, "trainer")

def load_name_mapping():
    name_map = {}
    if os.path.exists(FACE_PATH):
        dirs = sorted([d for d in os.listdir(FACE_PATH) if os.path.isdir(os.path.join(FACE_PATH, d))], key=str.lower)
        for id_num, uname in enumerate(dirs):
            name_map[id_num] = uname
    return name_map

def train_face_model():
    name_map = load_name_mapping()
    faces, ids = [], []
    
    if not os.path.exists(FACE_PATH):
        return
    
    print("当前用户映射关系:")
    for id_num, uname in name_map.items():
        print(f"  ID {id_num} -> {uname}")
    
    # 统一尺寸
    target_size = (200, 200)
    
    # 遍历每个用户的文件夹
    for id_num, uname in name_map.items():
        user_dir = os.path.join(FACE_PATH, uname)
        print(f"\n处理用户: {uname} (ID: {id_num})")
        img_count = 0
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
                    img_count += 1
        print(f"  加载了 {img_count} 张图片")
    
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
        print(f"\n开始训练，共 {len(faces)} 张图片...")
        recognizer.train(faces, np.array(ids))
        model_path = os.path.join(TRAINER_PATH, "trainer.yml")
        recognizer.save(model_path)
        print(f"训练完成！模型已保存到: {model_path}")
        print(f"统一图片尺寸: {target_size}")
    else:
        print("没有找到训练图片！")

if __name__ == "__main__":
    print("=" * 50)
    print("修复并重新训练人脸识别模型")
    print("=" * 50)
    train_face_model()
    print("\n完成！现在可以运行主程序了。")
