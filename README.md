# 智能人脸识别与温控门禁系统

基于 OpenCV 和 STM32 的智能门禁系统，集成人脸识别、温度检测和串口通信功能。

## 项目介绍

这是一个完整的门禁控制系统，包含两部分：
- **上位机**：Python 实现的人脸识别系统，使用 OpenCV 进行人脸检测与识别
- **下位机**：STM32 实现的温度检测与门禁控制硬件

## 功能特性

### 人脸识别
- 基于 LBPH 算法的人脸识别
- 支持人脸录入和删除（密码保护）
- 自动训练模型
- 眼睛检测提高识别准确性

### 温度检测
- 通过串口接收 STM32 的温度数据
- 高温报警（阈值 37.3℃）
- 温度异常时拒绝开门

### 低功耗设计
- 待机模式下摄像头自动关闭
- STM32 触发时才启动识别
- 10秒无人自动休眠

### 串口通信
- 自动重连机制
- 实时数据传输
- 发送识别结果和温度信息

## 文件结构

```
.
├── Serial_read_write.py      # 主程序：人脸识别与串口通信
├── fix_and_retrain.py        # 辅助工具：重新训练人脸模型
├── face_dataset/             # 人脸数据集（已忽略）
├── trainer/                  # 训练模型（已忽略）
└── Serial to Serial_Door/    # STM32 项目源码
    ├── Core/                 # STM32 核心代码
    ├── Drivers/              # STM32 HAL 驱动
    └── MDK-ARM/              # Keil 项目文件
```

## 使用说明

### 环境要求

```bash
pip install opencv-python opencv-contrib-python numpy pyserial
```

### 配置

编辑 `Serial_read_write.py` 中的配置：

```python
SERIAL_PORT = "COM16"          # 修改为你的串口号
SERIAL_BAUDRATE = 115200      # 波特率
SAVE_PASSWORD = "123456"      # 修改默认密码
TEMP_THRESHOLD = 37.3         # 温度阈值
```

### 运行

```bash
python Serial_read_write.py
```

### 键盘操作

- `s` - 保存/录入新人脸
- `d` - 删除已有人脸
- `q` - 退出程序

## STM32 项目

STM32 项目使用 Keil MDK 开发，主要功能：
- 温度传感器数据采集
- 人体检测触发人脸识别
- 门禁控制（继电器）
- 串口通信协议

## 技术栈

- **Python 3.x**
- **OpenCV** - 计算机视觉
- **LBPH 人脸识别算法**
- **STM32F103** - 微控制器
- **PySerial** - 串口通信

## 注意事项

- `face_dataset/` 和 `trainer/` 目录已在 .gitignore 中忽略
- 使用前请确保正确配置串口号
- 人脸录入需要密码验证（默认：123456）