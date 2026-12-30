#!/usr/bin/env python3
#
#  Run this on the robot (raspberry pi)
#

import os
import signal
import zmq
import time
import sys
import subprocess
import threading
from datetime import datetime

import Adafruit_GPIO.SPI as SPI
import Adafruit_SSD1306
from PIL import Image
from PIL import ImageDraw
from PIL import ImageFont


# Reduces the jitter on the servos
os.environ["GPIOZERO_PIN_FACTORY"] = "pigpio"
# os.system("sudo pigpiod")


import RPi.GPIO as GPIO
from gpiozero import DigitalOutputDevice, PWMOutputDevice, Servo


CONTROL_PORT = 7141
VIDEO_PORT = 7140
Done = False

# Camera angle servo control
pinH = 20
pinV = 21

# Laser control
pinLaser = 19

# Headlight control
pinHeadlight = 17

# Emergency pusher
pinEmergencyPusher = 22

servoH = Servo( pinH )
servoV = Servo( pinV )
servoH.mid()
servoV.mid()

# Emergency pusher is type UCTRONICS 270 degree servo.
# it has a min/max pulse width range of 0.5/2.5 ms
servoEmergencyPusher = Servo( pinEmergencyPusher, min_pulse_width=0.0005, max_pulse_width=0.0025, initial_value=-0.9 )

# tread DC motor control
pin_ENA = 18 # grey    <--|
pin_IN1 = 23 # white      |-- Left
pin_IN2 = 24 # black   <--|

pin_IN3 = 25 # brown   <--|
pin_IN4 = 12 # red        |-- Right
pin_ENB = 16 # orange  <--|


# Time of last command received (used for deadman-switch)
last_received_command_time = datetime.now()

power_left  = 0.0
power_right = 0.0
motors_stopped = True
headlight_power = 0.5
headlight_on = False
raspi_status = []

GPIO.setmode( GPIO.BCM )
left_enable = PWMOutputDevice(pin_ENA, frequency=2000)
right_enable = PWMOutputDevice(pin_ENB, frequency=2000)
left_in1 = DigitalOutputDevice(pin_IN1)
left_in2 = DigitalOutputDevice(pin_IN2)
right_in3 = DigitalOutputDevice(pin_IN3)
right_in4 = DigitalOutputDevice(pin_IN4)
headlight = PWMOutputDevice(pinHeadlight, frequency=2000)

GPIO.setup( pinLaser, GPIO.OUT )
GPIO.output(pinLaser, True)  # high is off

# Initialize onboard display
RST = None     # on the PiOLED this pin isnt used
DC = 23
SPI_PORT = 0
SPI_DEVICE = 0
disp = Adafruit_SSD1306.SSD1306_128_32(rst=RST) # 128x32 display with hardware I2C:
disp.begin()
disp.clear()
disp.display()
padding=-2
top = padding
width = disp.width
height = disp.height
image = Image.new('1', (width, height)) # Create blank image for drawing. '1' for 1-bit color.
draw = ImageDraw.Draw(image) # Get drawing object to draw on image.
draw.rectangle((0,0,width,height), outline=0, fill=0) # Clear screen
font = ImageFont.load_default() # Load default font.
draw.text((10, top+8),  '... starting up ....', font=font, fill=255)
disp.image(image)
disp.display()

# Video is streamed by separate process
video_stream_proc = None
video_destination = None
video_modes = [
	"--width 640 --height 480 --codec h264 --framerate 15 --bitrate 750000 --intra 15 --inline",
	"--width 960 --height 720 --codec h264 --framerate 15 --bitrate 1200000 --intra 15 --inline",
	"--width 1296 --height 972 --codec h264 --framerate 10 --bitrate 2000000 --intra 10 --inline",
	]
video_mode_idx = 0

#------------------------------
# StartVideoStream
#
# The camera has multiple modes it can capture in (see result below).
# The images may also be delivered in a different format than they are
# captured. I had problems using mode 2592x1944 and sending the full
# sized images, but capturing in that mode and sending 1296x972 seemed
# to work fine.
#
# There are also multiple codecs. I tested the h264 and mjpeg codecs
# with mode 1296:972 and monitored the bandwith with iftop. The h264
# took up less bandwidth (~1.8Mb vs. ~2.8Mb) with no noticable visual
# difference. (This was at 6 famres/sec). The h264 codec also took up
# < 10% of CPU while mjpeg took up >100%.
#
# The default profile is 640x480 H.264 at 15 fps and 750 kbps. Higher
# profiles are retained for cases where the radio link is strong enough.
#
#
# pi@raspberrypi:~ $ rpicam-vid --list-cameras
# Available cameras
# -----------------
# 0 : ov5647 [2592x1944] (/base/soc/i2c0mux/i2c@1/ov5647@36)
#    Modes: 'SGBRG10_CSI2P' : 640x480 [58.92 fps - (16, 0)/2560x1920 crop]
#                             1296x972 [43.25 fps - (0, 0)/2592x1944 crop]
#                             1920x1080 [30.62 fps - (348, 434)/1928x1080 crop]
#                             2592x1944 [15.63 fps - (0, 0)/2592x1944 crop]
#------------------------------
def StartVideoStream():
	global video_stream_proc
	global video_modes, video_mode_idx, video_destination
	
	video_mode = video_modes[video_mode_idx % len(video_modes)]

	try:
		pids = subprocess.check_output(
			['pgrep', '-x', 'rpicam-vid'],
			stderr=subprocess.DEVNULL,
			text=True
		).split()
		for pid_text in pids:
			pid = int(pid_text)
			try:
				os.kill(pid, signal.SIGTERM)
			except ProcessLookupError:
				pass
	except (subprocess.CalledProcessError, FileNotFoundError):
		pids = []

	if pids:
		time.sleep(1)
		for pid_text in pids:
			pid = int(pid_text)
			try:
				os.kill(pid, 0)
			except ProcessLookupError:
				continue
			try:
				os.kill(pid, signal.SIGKILL)
			except ProcessLookupError:
				pass

	if video_stream_proc and video_stream_proc.poll() is None:
		video_stream_proc.terminate()
		try:
			video_stream_proc.wait(timeout=2)
		except subprocess.TimeoutExpired:
			video_stream_proc.kill()
			video_stream_proc.wait()

	if video_destination:
		output = 'udp://{}:{}'.format(video_destination, VIDEO_PORT)
		listen_args = ['-t', '0', '-n', '--flush=1']
	else:
		output = 'tcp://0.0.0.0:{}'.format(VIDEO_PORT)
		listen_args = ['-t', '0', '-n', '--listen', '--flush=1']

	cmd = ['rpicam-vid'] + listen_args + video_mode.split() + ['-o', output]
	print('Starting video stream with command:')
	print('   ' + ' '.join(cmd))
	video_stream_proc = subprocess.Popen( cmd )


#------------------------------
# SetMotorPower
#------------------------------
def SetMotorPower(powerL, powerR):
	global power_left, power_right, motors_stopped
	power_left = max(-1.0, min(float(powerL), 1.0))
	power_right = max(-1.0, min(float(powerR), 1.0))
	motors_stopped = False
	left_in1.value = power_left < 0.0
	left_in2.value = power_left > 0.0
	right_in3.value = power_right > 0.0
	right_in4.value = power_right < 0.0
	left_enable.value = abs(power_left)
	right_enable.value = abs(power_right)


def StopMotors():
	global motors_stopped
	motors_stopped = True
	left_enable.off()
	right_enable.off()
	left_in1.off()
	left_in2.off()
	right_in3.off()
	right_in4.off()


def motor_safety_thread():
	global Done
	while not Done:
		time_since_last_command = (datetime.now() - last_received_command_time).total_seconds()
		if (time_since_last_command > 1.0) and (not motors_stopped):
			print('No commands received for at least 1 second. Stopping motors')
			StopMotors()
		time.sleep(0.05)


#------------------------------
# move
#------------------------------
def move( powerL, powerR, t ):
	SetMotorPower(powerL, powerR)
	time.sleep( t )
	StopMotors()

#------------------------------
# onboard_display_update_thread
#------------------------------
def onboard_display_update_thread():
	global raspi_status

	while not Done:
		# Draw a black filled box to clear the image.
		draw.rectangle((0,0,width,height), outline=0, fill=0)

		# Shell scripts for system monitoring from here : https://unix.stackexchange.com/questions/119126/command-to-display-memory-usage-disk-usage-and-cpu-load
		cmd = "hostname -I"
		IP = subprocess.check_output(cmd, shell = True )
		#cmd = "top -bn1 | grep load | awk '{printf \"CPU Load: %.2f\", $(NF-2)}'"
		cmd = "top -bn1 | grep Cpu | awk '{printf \"%.2f\", $(NF-9)}'"
		CPU = subprocess.check_output(cmd, shell = True )
		CPU = "CPU: %.2f%%" % (100.0-float(str(CPU,'utf-8')))
		cmd = "free -m | awk 'NR==2{printf \"Mem: %s/%sMB %.2f%%\", $3,$2,$3*100/$2 }'"
		MemUsage = subprocess.check_output(cmd, shell = True )
		cmd = "df -h | awk '$NF==\"/\"{printf \"Disk: %d/%dGB %s\", $3,$2,$5}'"
		Disk = subprocess.check_output(cmd, shell = True )
		cmd = "vcgencmd measure_temp |cut -f 2 -d '='"
		temp = subprocess.check_output(cmd, shell = True )
		
		# Copy lines into global list so it can be sent to remote host upon request
		raspi_status = [
			"IP: " + str(IP,'utf-8'),
			str(CPU) + " " + str(temp,'utf-8'),
			str(MemUsage,'utf-8'),
			str(Disk,'utf-8')
		]

		# Write all lines of text.
		x=0
		y=top
		for line in raspi_status:
			draw.text((x, y),  line, font=font, fill=255)
			y += 8

		# Display image.
		disp.image(image)
		disp.display()
		time.sleep(5.)


#------------------------------
# video_stream_monitoring_thread
#------------------------------
def video_stream_monitoring_thread():
	global video_stream_proc
	global Done
	while not Done:
		if video_stream_proc:
			processRunning = video_stream_proc.poll() is None
			if not processRunning:
				# Video stream not running. Restart it.
				StartVideoStream()
		time.sleep(3) # only check every 3 seconds (also prevents restarting too often)


# Several threads run asynchronously to handle various things
all_threads = []
all_threads.append( {'name':'safety'   , 'target':motor_safety_thread           , 'proc':None})
all_threads.append( {'name':'display'  , 'target':onboard_display_update_thread , 'proc':None})
all_threads.append( {'name':'videomon' , 'target':video_stream_monitoring_thread, 'proc':None})

#------------------------------
# StartAllThreads
#------------------------------
def StartAllThreads():
	global Done
	Done = False
	for t in all_threads:
		t['proc'] = threading.Thread( target=t['target'] )
		print('Starting thread for '+t['name'])
		t['proc'].start()

#------------------------------
# StopAllThreads
#------------------------------
def StopAllThreads():
	global Done
	print('Stopping all threads ...')
	Done = True
	for t in all_threads:
		print('  Joining thread for '+t['name'])
		t['proc'].join()



#=============================================================================

context = zmq.Context()
socket = context.socket(zmq.ROUTER)
socket.setsockopt(zmq.SNDHWM, 10)
socket.bind("tcp://*:%d" % CONTROL_PORT)

print("Listening on port %d ..." % CONTROL_PORT)

StartVideoStream()
StartAllThreads()


# Server loop
while not Done:
	#  Wait for next request from client
	client_id, sequence, command = socket.recv_multipart()
	sequence = sequence.decode()
	command = command.decode()
	routine_commands = (
		command.startswith('set_tread_power') or
		command.startswith('stop_motors')
	)
	if not routine_commands:
		print("Received request: " + command)
	last_received_command_time = datetime.now()
	if command.startswith('Hello'):
		mess = "Hola'!"

	elif command.startswith('quit'):
		Done = True
		mess = "Quitting ..."

	elif command.startswith('start_video_stream'):
		print(video_stream_proc)
		if video_stream_proc and video_stream_proc.poll() is None:
			mess = 'Video stream already started. Start request ignored'
		else:
			StartVideoStream()
			mess = 'Video stream started'

	elif command.startswith('stop_video_stream'):
		if video_stream_proc :
			print('Killing video stream process ' + str(video_stream_proc.pid) + ' ...')
			video_stream_proc.kill()
			time.sleep(1.0)
			mess = 'Video stream process ' + str(video_stream_proc.pid) + ' killed'
			video_stream_proc = None
		else:
			mess = 'Video stream not started. Stop request ignored'

	elif command.startswith('change_video_mode'):
		video_mode_idx += 1
		video_mode = video_modes[video_mode_idx % len(video_modes)]
		print('Restarting video stream in mode: '+video_mode)
		StartVideoStream()
		mess = 'Video mode changed to: ' + video_mode

	elif command.startswith('set_video_destination'):
		video_destination = command.split()[1]
		StartVideoStream()
		mess = 'Video destination set to ' + video_destination

	elif command.startswith('set_camera_angles'):
		[angleH, angleV] = command.split()[1:]
		mess = 'Setting camera angles to ' + angleH + ', ' + angleV
		servoH.value = float(angleH)
		servoV.value = float(angleV)

	elif command.startswith('stop_camera_servos'):
		mess = 'Stopping camera servos'
		servoH.detach()
		servoV.detach()

	elif command.startswith('set_emergency_pusher_angle'):
		angle_emergency_pusher = command.split()[1]
		mess = 'Setting emergency pusher angle to ' + angle_emergency_pusher
		servoEmergencyPusher.value = float(angle_emergency_pusher)

	elif command.startswith('stop_emergency_pusher_servo'):
		mess = 'Stopping emergency pusher servo'
		servoEmergencyPusher.detach()

	elif command.startswith('set_tread_power'):
		[powerL, powerR] = command.split()[1:]
		mess = 'Setting tread power to ' + powerL + ', ' + powerR
		SetMotorPower(powerL, powerR)

	elif command.startswith('stop_motors'):
		StopMotors()
		mess = 'Stopping motors'

	elif command.startswith('set_laser_on'):
		GPIO.output(pinLaser, False)
		mess = "Laser on"

	elif command.startswith('set_laser_off'):
		GPIO.output(pinLaser, True)
		mess = "Laser off"

	elif command.startswith('set_headlight_on'):
		headlight_on = True
		headlight.value = headlight_power
		mess = "Headlight on"

	elif command.startswith('set_headlight_off'):
		headlight_on = False
		headlight.off()
		mess = "Headlight off"

	elif command.startswith('set_headlight_power'):
		headlight_power = max(0.0, min(float(command.split()[1]), 1.0))
		if headlight_on:
			headlight.value = headlight_power
		mess = "Headlight power set to %f" % headlight_power

	elif command.startswith('get_raspi_status'):
		mess = '\n'.join(raspi_status)

	elif command.startswith('reset_tread_threads'):
		mess = 'Hardware PWM is active; thread reset is not required'

	else:
		mess = 'Unknown command: ' + command
	
	if sequence != "0":
		socket.send_multipart([client_id, sequence.encode(), mess.encode()])

# Cleanup
StopMotors()
StopAllThreads()
if video_stream_proc and video_stream_proc.poll() is None:
	video_stream_proc.terminate()
	try:
		video_stream_proc.wait(timeout=2)
	except subprocess.TimeoutExpired:
		video_stream_proc.kill()
		video_stream_proc.wait()
left_enable.close()
right_enable.close()
left_in1.close()
left_in2.close()
right_in3.close()
right_in4.close()
headlight.close()
GPIO.cleanup()
