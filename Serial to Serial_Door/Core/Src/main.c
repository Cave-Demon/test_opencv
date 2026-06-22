/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file           : main.c
  * @brief          : Main program body
  ******************************************************************************
  */
/* USER CODE END Header */
#include "main.h"
#include "usart.h"
#include "gpio.h"
#include <stdio.h>
#include <string.h>

#define LENGTH 256

// ESP8266 配置参数 (请根据您的实际情况修改)
#define WIFI_SSID     "zhangjie"
#define WIFI_PWD      "zhangjie"
#define TCP_IP        "10.177.143.63"
#define TCP_PORT      "8080"

// 温度阈值配置
#define TEMP_MIN_TRIGGER 30.0f  // 开启识别的最低温度阈值 (有人靠近)
#define TEMP_MAX_LIMIT   37.3f  // 拒绝开门的高温上限

// 硬件单字节接收变量
uint8_t u1_rx_byte, u2_rx_byte, u3_rx_byte;

// 累积缓存
uint8_t temp1[LENGTH] = {0};
uint8_t temp2[LENGTH] = {0};
uint8_t temp3[LENGTH] = {0};
volatile uint16_t u1_total_len = 0, u2_total_len = 0, u3_total_len = 0;
volatile uint32_t u1_last_tick = 0, u2_last_tick = 0, u3_last_tick = 0;

float current_temp = 25.0f; // 初始设为常温
uint8_t is_high_temp = 0;
uint8_t esp8266_ready = 0; // 新增：记录 TCP 连接状态

void SystemClock_Config(void);
void MX_TIM2_Init(void);
void USART_Print(UART_HandleTypeDef *huart, char *str);
void USART_ShowData(char *title, uint8_t *data, uint16_t len);
uint8_t ESP8266_Init(void);
uint8_t ESP8266_SendCmd(char *cmd, char *reply, uint16_t timeout_ms);
void Set_Servo_Angle(float angle);
float Get_Temperature(void); // 获取串口三传感器温度

int main(void)
{
  HAL_Init();
  SystemClock_Config();
  MX_GPIO_Init();
  MX_USART1_UART_Init();
  MX_USART2_UART_Init();
  MX_USART3_UART_Init();
  MX_TIM2_Init();

  // 初始位置 0 度
  Set_Servo_Angle(0); 
  HAL_Delay(500);
  Set_Servo_Angle(90); // 开机自检：转动到90度
  HAL_Delay(500);
  Set_Servo_Angle(0);  // 复位到0度
  USART_Print(&huart1, "Servo Self-Test Complete.\r\n");

  // 启动单字节中断接收
  HAL_UART_Receive_IT(&huart1, &u1_rx_byte, 1);
  HAL_UART_Receive_IT(&huart2, &u2_rx_byte, 1);
  HAL_UART_Receive_IT(&huart3, &u3_rx_byte, 1);

  HAL_Delay(1000); // 增加延时确保传感器完全启动

  // 初始化串口三传感器模式：发送 AA A5 04 05 01 0A 55 (移除回车换行)
  uint8_t sensor_init_cmd[] = {0xAA, 0xA5, 0x04, 0x05, 0x01, 0x0A, 0x55};
  HAL_UART_Transmit(&huart3, sensor_init_cmd, sizeof(sensor_init_cmd), 100);
  USART_Print(&huart1, "System Ready. Sensor Config Sent.\r\n");

  // 初始化 ESP8266
  USART_Print(&huart1, "Starting ESP8266 Initialization...\r\n");
  if (ESP8266_Init() == HAL_OK) {
    esp8266_ready = 1;
    USART_Print(&huart1, "ESP8266 Ready! Entering Passthrough Mode.\r\n");
  } else {
    esp8266_ready = 0;
    USART_Print(&huart1, "ESP8266 Init Failed! Reconnecting in background...\r\n");
  }

  uint32_t last_temp_tick = 0;
  uint32_t last_query_tick = 0;
  uint32_t last_tcp_check_tick = 0;

  while (1)
  {
    // TCP 自动重连逻辑
    if (HAL_GetTick() - last_tcp_check_tick > 5000)
    { 
        last_tcp_check_tick = HAL_GetTick();
        if (!esp8266_ready) { 
            if (ESP8266_Init() == HAL_OK) esp8266_ready = 1;
        }
    }

    // 定时发送测温命令
    if (HAL_GetTick() - last_query_tick > 500)
    { 
        last_query_tick = HAL_GetTick();
        uint8_t query_cmd[] = {0xAA, 0xA5, 0x03, 0x01, 0x04, 0x55};
        HAL_UART_Transmit(&huart3, query_cmd, 6, 100);
    }

    // 串口三处理：解析红外传感器协议
    if(u3_total_len >= 11)
    { 
        for(uint16_t i = 0; i <= u3_total_len - 11; i++)
        { 
            if(temp3[i] == 0xAA && temp3[i+1] == 0xA5 && temp3[i+10] == 0x55)
            { 
                uint8_t check_sum = 0;
                for(int j = 2; j <= 8; j++) check_sum += temp3[i+j];
                
                if(check_sum == temp3[i+9])
                { 
                    current_temp = (float)((temp3[i+5] << 8) | temp3[i+6]) / 10.0f;
                    u3_total_len = 0; // 解析成功后清空，精简处理
                    break;
                }
            }
        }
        if(u3_total_len > 100) u3_total_len = 0;
    }

    // 定时上报温度给 PC 并执行高温判断
    if (HAL_GetTick() - last_temp_tick > 500)
    { 
      last_temp_tick = HAL_GetTick();
      is_high_temp = (current_temp > TEMP_MAX_LIMIT);
      
      char temp_msg[32];
      sprintf(temp_msg, "TEMP:%.1f\n", current_temp);
      USART_Print(&huart1, temp_msg);

      if (is_high_temp) USART_Print(&huart1, "STATUS:HIGH_TEMP\n");
      if (current_temp > TEMP_MIN_TRIGGER) USART_Print(&huart1, "CMD:START_REC\n");
    }

    // 串口一处理：PC 识别结果转发
    if(u1_total_len > 0 && (HAL_GetTick() - u1_last_tick > 20))
    { 
      temp1[u1_total_len] = '\0'; 
      if(strstr((char*)temp1, "NAME:") && !strstr((char*)temp1, "Unknown"))
      { 
          // 转发至 TCP 客户端
          HAL_UART_Transmit(&huart2, temp1, u1_total_len, 200);
          
          // 舵机控制
          if(!is_high_temp && !strstr((char*)temp1, "high"))
          { 
              Set_Servo_Angle(90);
              USART_Print(&huart1, " -> [OPEN]\r\n");
          }
          else USART_Print(&huart1, " -> [DENIED]\r\n");
      }
      u1_total_len = 0; 
    }

    // 串口二处理：从 TCP (ESP8266) 接收数据
    if(u2_total_len > 0 && (HAL_GetTick() - u2_last_tick > 20))
    {
      temp2[u2_total_len] = '\0';

      // 核心修复：监控透传模式下的异常断开信号
      // 许多 ESP8266 固件在连接断开时会输出 "CLOSED" 或 "link is not valid"
      if (strstr((char *)temp2, "CLOSED") != NULL || strstr((char *)temp2, "link is not") != NULL)
      {
          esp8266_ready = 0;
          USART_Print(&huart1, "\r\n⚠️ TCP Connection Closed by Server.\r\n");
      }

      USART_Print(&huart1, "\r\n[TCP -> PC]: ");
      HAL_UART_Transmit(&huart1, temp2, u2_total_len, 100);

      // 同样在串口二接收端增加逻辑检查（如果数据是从 TCP 另一端发来的）
      if(strstr((char*)temp2, "NAME:") != NULL && strstr((char*)temp2, "Unknown") == NULL)
      {
          if(strstr((char*)temp2, "TEMP:0.0") != NULL)
          {
              Set_Servo_Angle(90);
              USART_Print(&huart1, " -> [MATCH!] Servo 90\r\n");
          }
      }
      
      u2_total_len = 0;
    }

    // 自动关门逻辑：如果舵机在90度位置，3秒后自动复位到0度
    static uint32_t open_tick = 0;
    if (TIM2->CCR2 == 1500) { // 1500 对应 90度
        if (open_tick == 0) open_tick = HAL_GetTick();
        if (HAL_GetTick() - open_tick > 3000) {
            Set_Servo_Angle(0);
            USART_Print(&huart1, "[Auto-Close]: Servo 0\r\n");
            open_tick = 0;
        }
    } else {
        open_tick = 0;
    }
  }
}

/**
 * @brief ESP8266 初始化函数
 */
uint8_t ESP8266_Init(void)
{
  char cmd_buf[128];
  uint8_t retry = 0;

  // 0. 尝试强制退出透传模式
  USART_Print(&huart1, "Forcing exit from Passthrough...\r\n");
  HAL_Delay(1000);   // 前静默
  USART_Print(&huart2, "+++"); 
  HAL_Delay(1500);   // 后静默

  // 1. 循环测试 AT 指令，直到模块响应 OK (最多尝试 10 次)
  USART_Print(&huart1, "Syncing AT...\r\n");
  while (retry < 10) {
      if (ESP8266_SendCmd("AT\r\n", "OK", 1000)) break;
      retry++;
      HAL_Delay(500);
  }
  if (retry >= 10) {
      USART_Print(&huart1, "AT Sync Failed! Module not responding OK.\r\n");
      return HAL_ERROR;
  }

  // 2. 关闭命令回显，减少干扰
  ESP8266_SendCmd("ATE0\r\n", "OK", 1000);

  // 3. 设置为 Station 模式
  if (!ESP8266_SendCmd("AT+CWMODE=1\r\n", "OK", 2000)) return HAL_ERROR;

  // 4. 连接 WiFi (20秒超时)
  sprintf(cmd_buf, "AT+CWJAP=\"%s\",\"%s\"\r\n", WIFI_SSID, WIFI_PWD);
  USART_Print(&huart1, "Connecting to WiFi...\r\n");
  if (!ESP8266_SendCmd(cmd_buf, "WIFI CONNECTED", 20000)) {
      USART_Print(&huart1, "WiFi Timeout! Check SSID/PWD.\r\n");
      return HAL_ERROR;
  }

  // 5. 设置单连接
  if (!ESP8266_SendCmd("AT+CIPMUX=0\r\n", "OK", 2000)) return HAL_ERROR;

  // 6. 连接 TCP 服务器 (10秒超时)
  sprintf(cmd_buf, "AT+CIPSTART=\"TCP\",\"%s\",%s\r\n", TCP_IP, TCP_PORT);
  USART_Print(&huart1, "Connecting to TCP Server...\r\n");
  if (!ESP8266_SendCmd(cmd_buf, "CONNECT", 10000)) {
      USART_Print(&huart1, "TCP Failed! Check Server.\r\n");
      return HAL_ERROR;
  }

  // 7. 开启并开始透传
  if (!ESP8266_SendCmd("AT+CIPMODE=1\r\n", "OK", 2000)) return HAL_ERROR;
  if (!ESP8266_SendCmd("AT+CIPSEND\r\n", ">", 2000)) return HAL_ERROR;

  return HAL_OK;
}

/**
 * @brief 发送 AT 指令并等待指定响应
 */
uint8_t ESP8266_SendCmd(char *cmd, char *reply, uint16_t timeout_ms)
{
  u2_total_len = 0; // 清空接收缓存
  memset(temp2, 0, LENGTH);
  
  USART_Print(&huart2, cmd); // 发送指令给 ESP8266
  
  uint32_t start_tick = HAL_GetTick();
  while (HAL_GetTick() - start_tick < timeout_ms)
  {
    if (u2_total_len > 0)
    {
      // 检查接收到的数据中是否包含期望的回应
      if (strstr((char *)temp2, reply) != NULL)
      {
        return 1; // 成功
      }
    }
    HAL_Delay(10);
  }
  return 0; // 超时失败
}

// 串口错误回调：清除错误并重启接收
void HAL_UART_ErrorCallback(UART_HandleTypeDef *huart)
{
  if(huart->Instance == USART1)
  {
    __HAL_UART_CLEAR_OREFLAG(huart);
    HAL_UART_Receive_IT(&huart1, &u1_rx_byte, 1);
  }
  else if(huart->Instance == USART2)
  {
    __HAL_UART_CLEAR_OREFLAG(huart);
    HAL_UART_Receive_IT(&huart2, &u2_rx_byte, 1);
  }
  else if(huart->Instance == USART3)
  {
    __HAL_UART_CLEAR_OREFLAG(huart);
    HAL_UART_Receive_IT(&huart3, &u3_rx_byte, 1);
  }
}

// 接收完成回调 (单字节模式)
void HAL_UART_RxCpltCallback(UART_HandleTypeDef *huart)
{
  if(huart->Instance == USART1)
  {
    if(u1_total_len < LENGTH)
    {
      temp1[u1_total_len++] = u1_rx_byte;
    }
    u1_last_tick = HAL_GetTick();
    HAL_UART_Receive_IT(&huart1, &u1_rx_byte, 1);
  }
  else if(huart->Instance == USART2)
  {
    if(u2_total_len < LENGTH)
    {
      temp2[u2_total_len++] = u2_rx_byte;
    }
    u2_last_tick = HAL_GetTick();
    HAL_UART_Receive_IT(&huart2, &u2_rx_byte, 1);
  }
  else if(huart->Instance == USART3)
  {
    if(u3_total_len < LENGTH)
    {
      temp3[u3_total_len++] = u3_rx_byte;
    }
    u3_last_tick = HAL_GetTick();
    HAL_UART_Receive_IT(&huart3, &u3_rx_byte, 1);
  }
}

// 移除旧的空闲中断回调，避免冲突
void HAL_UARTEx_RxEventCallback(UART_HandleTypeDef *huart, uint16_t Size)
{
}

void USART_Print(UART_HandleTypeDef *huart, char *str)
{
  HAL_UART_Transmit(huart, (uint8_t *)str, strlen(str), 100);
}

void USART_ShowData(char *title, uint8_t *data, uint16_t len)
{
  USART_Print(&huart1, title);
  USART_Print(&huart1, ": [");
  
  // 1. Print raw data
  HAL_UART_Transmit(&huart1, data, len, 100);
  USART_Print(&huart1, "] (HEX:");

  // 2. Print HEX for debugging
  char hex_buf[4];
  for(uint16_t i=0; i<len; i++)
  {
    sprintf(hex_buf, " %02X", data[i]);
    USART_Print(&huart1, hex_buf);
  }
  
  // 3. Print length
  char buf[32];
  sprintf(buf, ") (Len: %d)\r\n", len);
  USART_Print(&huart1, buf);
}

/**
 * @brief TIM2 初始化 (寄存器方式，避免缺少 HAL TIM 库文件)
 * 配置 PA1 为 TIM2_CH2 PWM 输出, 50Hz
 */
void MX_TIM2_Init(void)
{
  // 1. 开启时钟
  __HAL_RCC_TIM2_CLK_ENABLE();
  __HAL_RCC_GPIOA_CLK_ENABLE();

  // 2. 配置 PA1 为复用推挽输出 (AFPP)
  GPIO_InitTypeDef GPIO_InitStruct = {0};
  GPIO_InitStruct.Pin = GPIO_PIN_1;
  GPIO_InitStruct.Mode = GPIO_MODE_AF_PP;
  GPIO_InitStruct.Speed = GPIO_SPEED_FREQ_LOW;
  HAL_GPIO_Init(GPIOA, &GPIO_InitStruct);

  // 3. 配置定时器参数 (72MHz 主频)
  TIM2->PSC = 72 - 1;          // 预分频器: 72 -> 1MHz
  TIM2->ARR = 20000 - 1;       // 自动重装载值: 20000 -> 20ms (50Hz)
  
  // 4. 配置通道 2 为 PWM 模式 1
  TIM2->CCMR1 &= ~(0xFF << 8); // 清除 CH2 配置
  TIM2->CCMR1 |= (0x6 << 12);  // CH2 PWM Mode 1
  TIM2->CCMR1 |= (1 << 11);    // CH2 OC2PE (预装载使能)
  
  // 5. 使能通道 2 输出
  TIM2->CCER |= (1 << 4);      // CC2E = 1
  
  // 6. 使能定时器
  TIM2->CR1 |= (1 << 7);       // ARPE = 1
  TIM2->CR1 |= (1 << 0);       // CEN = 1 (启动计数)
}

/**
 * @brief 设置舵机角度
 * @param angle 0-180度
 */
void Set_Servo_Angle(float angle)
{
  // 50Hz PWM, 周期 20ms
  // 0.5ms -> 0度   => CCR = 500
  // 1.5ms -> 90度  => CCR = 1500
  // 2.5ms -> 180度 => CCR = 2500
  uint32_t pulse = (uint32_t)(500 + (angle * 2000.0 / 180.0));
  TIM2->CCR2 = pulse;
}

/**
 * @brief 获取串口三传感器温度
 */
float Get_Temperature(void)
{
    return current_temp;
}

void SystemClock_Config(void)
{
  RCC_OscInitTypeDef RCC_OscInitStruct = {0};
  RCC_ClkInitTypeDef RCC_ClkInitStruct = {0};
  RCC_OscInitStruct.OscillatorType = RCC_OSCILLATORTYPE_HSE;
  RCC_OscInitStruct.HSEState = RCC_HSE_ON;
  RCC_OscInitStruct.HSEPredivValue = RCC_HSE_PREDIV_DIV1;
  RCC_OscInitStruct.HSIState = RCC_HSI_ON;
  RCC_OscInitStruct.PLL.PLLState = RCC_PLL_ON;
  RCC_OscInitStruct.PLL.PLLSource = RCC_PLLSOURCE_HSE;
  RCC_OscInitStruct.PLL.PLLMUL = RCC_PLL_MUL9;
  if (HAL_RCC_OscConfig(&RCC_OscInitStruct) != HAL_OK) Error_Handler();
  RCC_ClkInitStruct.ClockType = RCC_CLOCKTYPE_HCLK|RCC_CLOCKTYPE_SYSCLK|RCC_CLOCKTYPE_PCLK1|RCC_CLOCKTYPE_PCLK2;
  RCC_ClkInitStruct.SYSCLKSource = RCC_SYSCLKSOURCE_PLLCLK;
  RCC_ClkInitStruct.AHBCLKDivider = RCC_SYSCLK_DIV1;
  RCC_ClkInitStruct.APB1CLKDivider = RCC_HCLK_DIV2;
  RCC_ClkInitStruct.APB2CLKDivider = RCC_HCLK_DIV1;
  if (HAL_RCC_ClockConfig(&RCC_ClkInitStruct, FLASH_LATENCY_2) != HAL_OK) Error_Handler();
}

void Error_Handler(void)
{
  __disable_irq();
  while (1){}
}
#ifdef USE_FULL_ASSERT
void assert_failed(uint8_t *file, uint32_t line){}
#endif