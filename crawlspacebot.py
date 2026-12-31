#!/usr/bin/env python3
#
#  Run this on the robot (raspberry pi)
#

import os
import signal
import zmq
import time
import sys
import argparse
import json
import subprocess
import threading
from datetime import datetime

from PIL import Image
from PIL import ImageDraw
from PIL import ImageFont
try:
	from luma.core.interface.serial import i2c
	from luma.oled.device import ssd1306
	from luma.core.error import DeviceNotFoundError
except ImportError:
	i2c = None
	ssd1306 = None
	DeviceNotFoundError = RuntimeError


# Use gpiozero's lgpio backend. pigpio/pigpiod does not support the Pi 5 RP1 GPIO.
from gpiozero import DigitalOutputDevice, PWMOutputDevice, Servo


parser = argparse.ArgumentParser(description='Crawlspace robot controller')
parser.add_argument(
	'-v', '--verbose',
	action='count',
	default=1,
	help='increase output verbosity (repeat for more detail)'
)
parser.add_argument(
	'--reassociate',
	action='store_true',
	help='allow automatic Wi-Fi reassociation after repeated gateway failures'
)
parser.add_argument(
	'--no-video',
	action='store_true',
	help='disable camera streaming and video process management'
)
parser.add_argument(
	'--no-robot-hardware',
	action='store_true',
	help='disable GPIO, servos, motors, laser, and headlight for telemetry-only testing'
)
args = parser.parse_args()
verbosity = args.verbose
allow_reassociate = args.reassociate
no_video = args.no_video
no_robot_hardware = args.no_robot_hardware


CONTROL_PORT = 7141
TELEMETRY_PORT = 7142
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

servoH = None
servoV = None
servoEmergencyPusher = None
if not no_robot_hardware:
	try:
		servoH = Servo(pinH)
		servoV = Servo(pinV)
		servoH.mid()
		servoV.mid()
	except (OSError, RuntimeError) as error:
		print('Camera servos unavailable: {}'.format(error))
		servoH = None
		servoV = None

# Emergency pusher is type UCTRONICS 270 degree servo.
# it has a min/max pulse width range of 0.5/2.5 ms
if not no_robot_hardware and servoEmergencyPusher is None:
	try:
		servoEmergencyPusher = Servo(pinEmergencyPusher, min_pulse_width=0.0005, max_pulse_width=0.0025, initial_value=-0.9)
	except (OSError, RuntimeError) as error:
		print('Emergency pusher unavailable: {}'.format(error))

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

left_enable = None
right_enable = None
left_in1 = None
left_in2 = None
right_in3 = None
right_in4 = None
headlight = None
laser = None
if not no_robot_hardware:
	try:
		left_enable = PWMOutputDevice(pin_ENA, frequency=2000)
		right_enable = PWMOutputDevice(pin_ENB, frequency=2000)
		left_in1 = DigitalOutputDevice(pin_IN1)
		left_in2 = DigitalOutputDevice(pin_IN2)
		right_in3 = DigitalOutputDevice(pin_IN3)
		right_in4 = DigitalOutputDevice(pin_IN4)
		headlight = PWMOutputDevice(pinHeadlight, frequency=2000)
		laser = DigitalOutputDevice(pinLaser, active_high=False, initial_value=False)
	except (OSError, RuntimeError) as error:
		print('Motor/headlight/laser hardware unavailable: {}'.format(error))

# Initialize onboard display
padding=-2
top = padding
disp = None
width = 128
height = 32
try:
	if not no_robot_hardware and i2c is not None and ssd1306 is not None:
		serial = i2c(port=1, address=0x3C)
		disp = ssd1306(serial)
except (OSError, RuntimeError, DeviceNotFoundError) as error:
	print('Onboard display unavailable: {}'.format(error))
image = Image.new('1', (width, height))
draw = ImageDraw.Draw(image) # Get drawing object to draw on image.
draw.rectangle((0,0,width,height), outline=0, fill=0) # Clear screen
font = ImageFont.load_default() # Load default font.
draw.text((10, top+8),  '... starting up ....', font=font, fill=255)
if disp is not None:
	disp.display(image)

# Video is streamed by separate process
video_stream_proc = None
video_modes = [
	"--mode 2592:1944 --width 1296 --height 972 --codec h264 --flush --framerate 10",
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
# Temporary comparison profile: 1296x972 H.264 at 10 fps, using the
# original capture and TCP listen transport.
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
	global video_modes, video_mode_idx
	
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

	output = 'tcp://0.0.0.0:{}'.format(VIDEO_PORT)
	listen_args = ['-t', '0', '-n', '--listen']
	cmd = ['rpicam-vid'] + listen_args + video_mode.split() + ['-o', output]
	print('Starting video stream with command:')
	print('   ' + ' '.join(cmd))
	video_stream_proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
		text=True)
	def LogVideoErrors():
		if video_stream_proc and video_stream_proc.stderr:
			for line in video_stream_proc.stderr:
				print('[rpicam-vid] ' + line.rstrip())
	threading.Thread(target=LogVideoErrors, daemon=True).start()


#------------------------------
# SetMotorPower
#------------------------------
def SetMotorPower(powerL, powerR):
	global power_left, power_right, motors_stopped
	power_left = max(-1.0, min(float(powerL), 1.0))
	power_right = max(-1.0, min(float(powerR), 1.0))
	motors_stopped = False
	if left_enable is None:
		return
	left_in1.value = power_left < 0.0
	left_in2.value = power_left > 0.0
	right_in3.value = power_right > 0.0
	right_in4.value = power_right < 0.0
	left_enable.value = abs(power_left)
	right_enable.value = abs(power_right)


def StopMotors():
	global motors_stopped
	motors_stopped = True
	if left_enable is None:
		return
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
		if disp is not None:
			disp.display(image)
		time.sleep(5.)


#------------------------------
# video_stream_monitoring_thread
#------------------------------
def video_stream_monitoring_thread():
	global video_stream_proc
	global Done
	while not Done:
		if no_video:
			time.sleep(3)
			continue
		if video_stream_proc:
			processRunning = video_stream_proc.poll() is None
			if not processRunning:
				# Video stream not running. Restart it.
				StartVideoStream()
		time.sleep(3) # only check every 3 seconds (also prevents restarting too often)


def read_cpu_usage():
	try:
		fields = open('/proc/stat').readline().split()
		values = [int(value) for value in fields[1:]]
		idle = values[3] + (values[4] if len(values) > 4 else 0)
		total = sum(values)
		return total, idle
	except (OSError, ValueError, IndexError):
		return None, None


previous_cpu = read_cpu_usage()


def get_network_stats():
	rx_bytes = tx_bytes = 0
	try:
		for line in open('/proc/net/dev'):
			if ':' not in line:
				continue
			interface, values = line.split(':', 1)
			interface = interface.strip()
			fields = values.split()
			if interface != 'lo' and (interface.startswith('wl') or interface.startswith('en') or interface.startswith('eth')):
				rx_bytes += int(fields[0])
				tx_bytes += int(fields[8])
	except (OSError, ValueError, IndexError):
		pass
	return rx_bytes, tx_bytes


previous_network = get_network_stats()
gateway_failures = 0
wifi_reconnect_attempts = 0
last_known_gateway = None


def get_wifi_interface():
	try:
		for interface in os.listdir('/sys/class/net'):
			if interface.startswith('wl'):
				return interface
		for line in open('/proc/net/wireless'):
			fields = line.split()
			if len(fields) >= 4:
				return fields[0].rstrip(':')
	except OSError:
		pass
	return 'wlan0'


def get_wifi_rssi():
	interface = get_wifi_interface()
	try:
		for line in open('/proc/net/wireless'):
			fields = line.split()
			if len(fields) >= 4 and fields[0].rstrip(':') == interface:
				return int(float(fields[2].rstrip('.')))
	except (OSError, ValueError):
		pass
	try:
		output = subprocess.check_output(
			['iw', 'dev', interface, 'link'],
			stderr=subprocess.DEVNULL,
			text=True,
			timeout=2
		)
		for line in output.splitlines():
			if 'signal:' in line:
				return int(line.split()[1])
	except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError, ValueError, IndexError):
		pass
	return None


def get_gateway_status():
	global last_known_gateway
	gateway = last_known_gateway
	try:
		for line in open('/proc/net/route'):
			fields = line.split()
			if len(fields) >= 8 and fields[1] == '00000000' and int(fields[3], 16) & 0x3:
				gateway = '.'.join(str(int(fields[2][i:i+2], 16)) for i in range(6, -1, -2))
				last_known_gateway = gateway
				break
	except (OSError, ValueError, IndexError):
		pass
	gateway_reachable = False
	if gateway:
		try:
			result = subprocess.run(
				['ping', '-c', '1', '-W', '1', gateway],
				stdout=subprocess.DEVNULL,
				stderr=subprocess.DEVNULL,
				timeout=2
			)
			gateway_reachable = result.returncode == 0
		except (OSError, subprocess.TimeoutExpired):
			pass
	return gateway, gateway_reachable


def get_wifi_link_state():
	interface = get_wifi_interface()
	try:
		with open('/sys/class/net/{}/operstate'.format(interface)) as operstate:
			return operstate.read().strip()
	except OSError:
		return 'unknown'


def get_wifi_status():
	interface = get_wifi_interface()
	status = {'interface': interface, 'ssid': None, 'bssid': None, 'wpa_state': None, 'ip_address': None}
	try:
		output = subprocess.check_output(
			['ip', '-j', 'addr', 'show', 'dev', interface],
			stderr=subprocess.DEVNULL,
			text=True,
			timeout=2
		)
		addresses = json.loads(output)
		for address in addresses:
			for entry in address.get('addr_info', []):
				if entry.get('family') == 'inet':
					status['ip_address'] = entry.get('local')
					break
	except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError, ValueError, json.JSONDecodeError):
		pass
	if status['ip_address'] is None:
		try:
			addresses = subprocess.check_output(
				['hostname', '-I'],
				stderr=subprocess.DEVNULL,
				text=True,
				timeout=2
			).split()
			if addresses:
				status['ip_address'] = addresses[0]
		except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError):
			pass
	try:
		output = subprocess.check_output(
			['wpa_cli', '-i', interface, 'status'],
			stderr=subprocess.DEVNULL,
			text=True,
			timeout=2
		)
		for line in output.splitlines():
			key, sep, value = line.partition('=')
			if not sep:
				continue
			if key == 'ssid':
				status['ssid'] = value
			elif key == 'bssid':
				status['bssid'] = value
			elif key == 'wpa_state':
				status['wpa_state'] = value
			elif key == 'ip_address':
				status['ip_address'] = value
	except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError):
		pass
	try:
		output = subprocess.check_output(
			['iw', 'dev', interface, 'link'],
			stderr=subprocess.DEVNULL,
			text=True,
			timeout=2
		)
		for line in output.splitlines():
			stripped = line.strip()
			if stripped.startswith('Connected to '):
				status['bssid'] = status['bssid'] or stripped.split()[2]
			elif stripped.startswith('SSID:'):
				status['ssid'] = status['ssid'] or stripped.partition(':')[2].strip()
		if status['bssid']:
			status['wpa_state'] = status['wpa_state'] or 'COMPLETED'
	except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError):
		pass
	return status


def get_video_connection_count():
	try:
		port_hex = format(VIDEO_PORT, '04X')
		count = 0
		for line in open('/proc/net/tcp'):
			fields = line.split()
			if len(fields) >= 4 and fields[1].endswith(':{}'.format(port_hex)) and fields[3] == '01':
				count += 1
		return count
	except (OSError, ValueError, IndexError):
		return None


def telemetry_thread():
	global Done, gateway_failures, wifi_reconnect_attempts
	publisher = context.socket(zmq.PUB)
	publisher.setsockopt(zmq.LINGER, 0)
	publisher.bind("tcp://*:%d" % TELEMETRY_PORT)
	global previous_cpu, previous_network
	while not Done:
		gateway, gateway_reachable = get_gateway_status()
		if gateway_reachable:
			gateway_failures = 0
		else:
			gateway_failures += 1
			if allow_reassociate and gateway_failures == 3:
				try:
					subprocess.run(
						['wpa_cli', '-i', get_wifi_interface(), 'reassociate'],
						stdout=subprocess.DEVNULL,
						stderr=subprocess.DEVNULL,
						timeout=3
					)
					wifi_reconnect_attempts += 1
				except (OSError, subprocess.TimeoutExpired):
					pass
		current_cpu = read_cpu_usage()
		current_network = get_network_stats()
		cpu_percent = None
		if previous_cpu[0] is not None and current_cpu[0] is not None:
			total_delta = current_cpu[0] - previous_cpu[0]
			idle_delta = current_cpu[1] - previous_cpu[1]
			if total_delta:
				cpu_percent = round(100.0 * (1.0 - idle_delta / total_delta), 1)
		previous_cpu = current_cpu

		rx_delta = current_network[0] - previous_network[0]
		tx_delta = current_network[1] - previous_network[1]
		previous_network = current_network
		available_mb = None
		try:
			meminfo = dict(
				(line.split()[0].rstrip(':'), int(line.split()[1]))
				for line in open('/proc/meminfo')
				if len(line.split()) >= 2
			)
			available_mb = round(meminfo.get('MemAvailable', meminfo.get('MemFree', 0)) / 1024.0, 1)
		except (OSError, ValueError):
			pass

		payload = {
			'timestamp': time.time(),
			'cpu_percent': cpu_percent,
			'available_ram_mb': available_mb,
			'rx_bytes_per_2s': rx_delta,
			'tx_bytes_per_2s': tx_delta,
			'wifi_rssi_dbm': get_wifi_rssi(),
			'wifi_link_state': get_wifi_link_state(),
			'wifi_gateway': gateway,
			'wifi_gateway_reachable': gateway_reachable,
			'wifi_reconnect_attempts': wifi_reconnect_attempts,
			'wifi_status': get_wifi_status(),
			'video_tcp_connections': get_video_connection_count(),
			'video_running': False if no_video else bool(video_stream_proc and video_stream_proc.poll() is None),
			'target_fps': None if no_video else (int(video_modes[video_mode_idx % len(video_modes)].split('framerate ')[1].split()[0]) if 'framerate ' in video_modes[video_mode_idx % len(video_modes)] else None),
		}
		publisher.send_json(payload)
		if verbosity >= 2:
			print('Telemetry: ' + json.dumps(payload, sort_keys=True))
		time.sleep(2)
	publisher.close()


# Several threads run asynchronously to handle various things
all_threads = []
all_threads.append( {'name':'safety'   , 'target':motor_safety_thread           , 'proc':None})
all_threads.append( {'name':'display'  , 'target':onboard_display_update_thread , 'proc':None})
all_threads.append( {'name':'videomon' , 'target':video_stream_monitoring_thread, 'proc':None})
all_threads.append( {'name':'telemetry', 'target':telemetry_thread               , 'proc':None})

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
socket.setsockopt(zmq.RCVTIMEO, 500)
socket.bind("tcp://*:%d" % CONTROL_PORT)

print("Listening on port %d ..." % CONTROL_PORT)

if not no_video:
	StartVideoStream()
StartAllThreads()

def request_shutdown(signum, frame):
	global Done
	print("\nShutdown requested")
	Done = True
	StopMotors()

signal.signal(signal.SIGINT, request_shutdown)
signal.signal(signal.SIGTERM, request_shutdown)

# Server loop
while not Done:
	#  Wait for next request from client
	try:
		client_id, sequence, command = socket.recv_multipart()
	except zmq.Again:
		continue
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

	elif command.startswith('ping'):
		mess = "pong"

	elif command.startswith('quit'):
		Done = True
		mess = "Quitting ..."

	elif command.startswith('start_video_stream'):
		if no_video:
			mess = 'Video disabled by --no-video'
			print(mess)
			if sequence != "0":
				socket.send_multipart([client_id, sequence.encode(), mess.encode()])
			continue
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
		if no_video:
			mess = 'Video disabled by --no-video'
			print(mess)
			if sequence != "0":
				socket.send_multipart([client_id, sequence.encode(), mess.encode()])
			continue
		video_mode_idx += 1
		video_mode = video_modes[video_mode_idx % len(video_modes)]
		print('Restarting video stream in mode: '+video_mode)
		StartVideoStream()
		mess = 'Video mode changed to: ' + video_mode

	elif command.startswith('set_camera_angles'):
		[angleH, angleV] = command.split()[1:]
		mess = 'Setting camera angles to ' + angleH + ', ' + angleV
		if servoH is not None:
			servoH.value = float(angleH)
			servoV.value = float(angleV)
		else:
			mess = 'Camera servos unavailable'

	elif command.startswith('stop_camera_servos'):
		mess = 'Stopping camera servos'
		if servoH is not None:
			servoH.detach()
			servoV.detach()

	elif command.startswith('set_emergency_pusher_angle'):
		angle_emergency_pusher = command.split()[1]
		mess = 'Setting emergency pusher angle to ' + angle_emergency_pusher
		if servoEmergencyPusher is not None:
			servoEmergencyPusher.value = float(angle_emergency_pusher)
		else:
			mess = 'Emergency pusher unavailable'

	elif command.startswith('stop_emergency_pusher_servo'):
		mess = 'Stopping emergency pusher servo'
		if servoEmergencyPusher is not None:
			servoEmergencyPusher.detach()

	elif command.startswith('set_tread_power'):
		[powerL, powerR] = command.split()[1:]
		mess = 'Setting tread power to ' + powerL + ', ' + powerR
		SetMotorPower(powerL, powerR)

	elif command.startswith('stop_motors'):
		StopMotors()
		mess = 'Stopping motors'

	elif command.startswith('set_laser_on'):
		if laser is not None:
			laser.on()
			mess = "Laser on"
		else:
			mess = "Laser unavailable"

	elif command.startswith('set_laser_off'):
		if laser is not None:
			laser.off()
			mess = "Laser off"
		else:
			mess = "Laser unavailable"

	elif command.startswith('set_headlight_on'):
		headlight_on = True
		if headlight is not None:
			headlight.value = headlight_power
			mess = "Headlight on"
		else:
			mess = "Headlight unavailable"

	elif command.startswith('set_headlight_off'):
		headlight_on = False
		if headlight is not None:
			headlight.off()
			mess = "Headlight off"
		else:
			mess = "Headlight unavailable"

	elif command.startswith('set_headlight_power'):
		headlight_power = max(0.0, min(float(command.split()[1]), 1.0))
		if headlight_on and headlight is not None:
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
if left_enable is not None:
	left_enable.close()
if right_enable is not None:
	right_enable.close()
if left_in1 is not None:
	left_in1.close()
if left_in2 is not None:
	left_in2.close()
if right_in3 is not None:
	right_in3.close()
if right_in4 is not None:
	right_in4.close()
if headlight is not None:
	headlight.close()
if laser is not None:
	laser.close()
if servoH is not None:
	servoH.close()
if servoV is not None:
	servoV.close()
if servoEmergencyPusher is not None:
	servoEmergencyPusher.close()
