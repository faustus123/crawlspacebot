#!/usr/bin/env python3
#
#  Run this on the mac
#

import zmq
import time
import sys
import argparse
import hid
import threading
import signal
from datetime import datetime
try:
	import cv2
	import numpy as np
except ImportError:
	cv2 = None
	np = None

parser = argparse.ArgumentParser(description='Crawlspace robot desktop controller')
parser.add_argument('host', nargs='?', default='192.168.1.2', help='robot IP address')
parser.add_argument('--no-video', action='store_true', help='disable video connection and show terminal telemetry')
args = parser.parse_args()
host = args.host
no_video = args.no_video

CONTROL_PORT = 7141
TELEMETRY_PORT = 7142
VIDEO_PORT = 7140

print("Setting host to: %s" % host)


camera_angleH_center =  0.208
camera_angleV_center = -0.310
camera_angleH = camera_angleH_center
camera_angleV = camera_angleV_center
treadL = 0.0;
treadR = 0.0
laserOn = False
headlightOn = False
headlightPower = 0.5
emergency_pusher_parked = -0.89
emergency_pusher_full   = 0.65
emergency_pusher_angle  = emergency_pusher_parked
last_move_command_send_time = datetime.now()

def LogitechReportToState( report ):
	state = {}
	state['left_joy_H'] = max( (float(report[0])-128.0)/127.0, -1.0)
	state['left_joy_V'] = max( (float(report[1])-128.0)/127.0, -1.0)
	state['right_joy_H'] = max( (float(report[2])-128.0)/127.0, -1.0)
	state['right_joy_V'] = max( (float(report[3])-128.0)/127.0, -1.0)
	dpad = report[4] & 0b00001111
	state['dpad_up'   ] = (dpad==0) or (dpad==1) or (dpad==7)
	state['dpad_down' ] = (dpad==3) or (dpad==4) or (dpad==5)
	state['dpad_left' ] = (dpad==5) or (dpad==6) or (dpad==7)
	state['dpad_right'] = (dpad==1) or (dpad==2) or (dpad==3)
	state['button_X'] = (report[4] & 0b00010000) != 0
	state['button_A'] = (report[4] & 0b00100000) != 0
	state['button_B'] = (report[4] & 0b01000000) != 0
	state['button_Y'] = (report[4] & 0b10000000) != 0
	state['bumper_left'  ] = (report[5] & 0b00000001) != 0
	state['bumper_right' ] = (report[5] & 0b00000010) != 0
	state['trigger_left' ] = (report[5] & 0b00000100) != 0
	state['trigger_right'] = (report[5] & 0b00001000) != 0
	state['back'         ] = (report[5] & 0b00010000) != 0
	state['start'        ] = (report[5] & 0b00100000) != 0
	state['L3'           ] = (report[5] & 0b01000000) != 0
	state['R3'           ] = (report[5] & 0b10000000) != 0
	return state


# Connect to robot
context = zmq.Context()
socket = context.socket(zmq.DEALER)
socket.setsockopt(zmq.LINGER, 0)
socket.setsockopt(zmq.SNDTIMEO, 500)
socket.setsockopt(zmq.RCVTIMEO, 750)
socket.setsockopt(zmq.SNDHWM, 10)
socket.setsockopt(zmq.RCVHWM, 10)
bind_addr = "tcp://{}:{}".format(host, CONTROL_PORT)
print( 'Binding to: ' + bind_addr)
socket.connect(bind_addr)
command_sequence = 0


def SendCommand(command, wait_for_reply=True):
	global command_sequence
	command_sequence += 1
	sequence = str(command_sequence) if wait_for_reply else "0"
	try:
		socket.send_multipart([sequence.encode(), command.encode()])
		if not wait_for_reply:
			return None
		while True:
			reply_sequence, reply = socket.recv_multipart()
			if reply_sequence.decode() == sequence:
				return reply.decode()
	except zmq.Again:
		print('Command timed out: ' + command)
		return None

# Send initial handshake message
print('Sending handshake command "Hello"')
message = SendCommand('Hello')
print('Received: {}'.format(message))

# Initialize camera angles
message = SendCommand('set_camera_angles %f %f' % (camera_angleH, camera_angleV), False)

# Initialize emergency pusher
message = SendCommand('set_emergency_pusher_angle %f' % (emergency_pusher_angle), False)

# Initialize treads to stopped
message = SendCommand('set_tread_power %f %f' % (treadL, treadR))

# Start video stream on robot
if not no_video:
	message = SendCommand('start_video_stream')
	print(message)

telemetry = {}
telemetry_lock = threading.Lock()
latency_ms = None
telemetry_received_at = 0


def telemetry_receiver():
	global telemetry, telemetry_received_at
	subscriber = context.socket(zmq.SUB)
	subscriber.setsockopt(zmq.LINGER, 0)
	subscriber.setsockopt(zmq.RCVTIMEO, 1000)
	subscriber.connect("tcp://{}:{}".format(host, TELEMETRY_PORT))
	subscriber.setsockopt(zmq.SUBSCRIBE, b"")
	while True:
		try:
			payload = subscriber.recv_json()
			with telemetry_lock:
				telemetry = payload
				telemetry_received_at = time.monotonic()
		except zmq.Again:
			pass


def ping_thread():
	global latency_ms
	pinger = context.socket(zmq.DEALER)
	pinger.setsockopt(zmq.LINGER, 0)
	pinger.setsockopt(zmq.SNDHWM, 2)
	pinger.setsockopt(zmq.RCVHWM, 2)
	pinger.setsockopt(zmq.SNDTIMEO, 500)
	pinger.setsockopt(zmq.RCVTIMEO, 750)
	pinger.connect("tcp://{}:{}".format(host, CONTROL_PORT))
	sequence = 0
	while True:
		sequence += 1
		seq = str(sequence)
		started = time.monotonic()
		try:
			pinger.send_multipart([seq.encode(), b"ping"])
			reply_sequence, reply = pinger.recv_multipart()
			if reply_sequence.decode() == seq:
				latency_ms = round((time.monotonic() - started) * 1000.0, 1)
		except zmq.Again:
			latency_ms = None
		time.sleep(2)


threading.Thread(target=telemetry_receiver, daemon=True).start()
threading.Thread(target=ping_thread, daemon=True).start()


def controller_thread():
	global camera_angleV, camera_angleH, treadL, treadR
	global laserOn, headlightOn, headlightPower, emergency_pusher_angle
	global last_move_command_send_time

	vendor_id = 0x0
	product_id = 0x0
	gamepad = None
	state = None
	for d in hid.enumerate():
		if d['product_string'] == 'Logitech Dual Action':
			vendor_id = int(d['vendor_id'])
			product_id = int(d['product_id'])
			print('Found Logictech gamepad: vendor_id=0x%x product_id=0x%x' % (vendor_id, product_id))
			gamepad = hid.Device(vid=vendor_id, pid=product_id)
			gamepad.nonblocking = True
	if not gamepad:
		print('Unable to find gamepad!')
		return

	last_R3 = False
	last_L3 = False
	last_start = False
	message = None
	while True:
		report = gamepad.read(512)
		if report:
			state = LogitechReportToState(report)
		else:
			time.sleep(0.050)
		if not state:
			continue

		last_camera_angleV = camera_angleV
		last_camera_angleH = camera_angleH
		if state['dpad_up']: camera_angleV -= 0.002
		if state['dpad_down']: camera_angleV += 0.002
		if state['dpad_left']: camera_angleH += 0.002
		if state['dpad_right']: camera_angleH -= 0.002
		camera_angleV = max(-1.0, min(camera_angleV, 1.0))
		camera_angleH = max(-1.0, min(camera_angleH, 1.0))
		if (last_L3 != state['L3']) and (last_L3 == False):
			camera_angleV = camera_angleV_center
			camera_angleH = camera_angleH_center
		last_L3 = state['L3']
		if (last_camera_angleV != camera_angleV) or (last_camera_angleH != camera_angleH):
			SendCommand('set_camera_angles %f %f' % (camera_angleH, camera_angleV), False)

		last_emergency_pusher_angle = emergency_pusher_angle
		if state['button_Y']: emergency_pusher_angle += 0.03
		if state['button_A']: emergency_pusher_angle -= 0.03
		emergency_pusher_angle = max(emergency_pusher_parked, min(emergency_pusher_angle, emergency_pusher_full))
		if last_emergency_pusher_angle != emergency_pusher_angle:
			SendCommand('set_emergency_pusher_angle %f' % emergency_pusher_angle, False)
			time.sleep(0.020)
			if emergency_pusher_angle == emergency_pusher_parked:
				SendCommand('stop_emergency_pusher_servo', False)

		if state['button_B'] != laserOn:
			laserOn = state['button_B']
			SendCommand('set_laser_on' if laserOn else 'set_laser_off', False)

		if (last_R3 != state['R3']) and (last_R3 == False):
			headlightOn = not headlightOn
			SendCommand('set_headlight_on' if headlightOn else 'set_headlight_off', False)
		last_R3 = state['R3']
		last_headlightPower = headlightPower
		if state['bumper_right']: headlightPower += 0.01
		if state['bumper_left']: headlightPower -= 0.01
		headlightPower = max(0.0, min(headlightPower, 1.0))
		if headlightPower != last_headlightPower:
			SendCommand('set_headlight_power %f' % headlightPower, False)

		last_treadL = treadL
		last_treadR = treadR
		treadL = -state['left_joy_V']
		treadR = -state['right_joy_V']
		if abs(treadL) < 0.1: treadL = 0.0
		if abs(treadR) < 0.1: treadR = 0.0
		if state['trigger_left']:
			asym = treadR
			treadR = treadL + asym
			treadL = treadL - asym
		if not state['trigger_right']:
			treadR *= 0.50
			treadL *= 0.50

		time_since_last_move = (datetime.now() - last_move_command_send_time).total_seconds()
		tread_changed = (last_treadL != treadL) or (last_treadR != treadR)
		treads_stopped = treadL == 0.0 and treadR == 0.0
		treads_were_moving = last_treadL != 0.0 or last_treadR != 0.0
		if treads_stopped and treads_were_moving:
			last_move_command_send_time = datetime.now()
			SendCommand('stop_motors', False)
		elif (tread_changed and time_since_last_move >= 0.05) or (time_since_last_move >= 1.0):
			last_move_command_send_time = datetime.now()
			if treads_stopped:
				SendCommand('stop_motors', False)
			else:
				SendCommand('set_tread_power %f %f' % (treadL, treadR), False)

		if state['button_X']:
			SendCommand('stop_camera_servos', False)
			SendCommand('stop_motors', False)

		if state['start'] and not last_start:
			SendCommand('reset_tread_threads', False)
			SendCommand('change_video_mode')
		last_start = state['start']


threading.Thread(target=controller_thread, daemon=True).start()

if no_video:
	print('Video disabled; reporting telemetry and control latency')
	try:
		while True:
			time.sleep(2)
			with telemetry_lock:
				current = dict(telemetry)
				telemetry_age = time.monotonic() - telemetry_received_at
			status = 'live' if telemetry and telemetry_age <= 6.0 else 'stale'
			print(
				'Telemetry: %s | RTT: %s | CPU: %s | RAM: %s MB | '
				'RX/TX: %s/%s bytes/2s | RSSI: %s dBm | Gateway: %s | '
				'Wi-Fi: %s | IP: %s'
				% (
					status,
					'%.1f ms' % latency_ms if latency_ms is not None else 'timeout',
					current.get('cpu_percent', 'n/a'),
					current.get('available_ram_mb', 'n/a'),
					current.get('rx_bytes_per_2s', 'n/a'),
					current.get('tx_bytes_per_2s', 'n/a'),
					current.get('wifi_rssi_dbm', 'n/a'),
					'reachable' if current.get('wifi_gateway_reachable') else 'unreachable',
					current.get('wifi_status', {}).get('wpa_state', 'n/a'),
					current.get('wifi_status', {}).get('ip_address', 'n/a')
				)
			)
	except KeyboardInterrupt:
		SendCommand('stop_motors', False)
	raise SystemExit(0)

if cv2 is None or np is None:
	print('OpenCV and NumPy are required: pip install opencv-python numpy')
	raise SystemExit(1)

capture = cv2.VideoCapture("tcp://{}:{}".format(host, VIDEO_PORT))
capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
capture.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 3000)
capture.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 3000)
cv2.namedWindow("Crawlspacebot", cv2.WINDOW_NORMAL)

received_frames = 0
frame_window_start = time.monotonic()
received_fps = 0.0
stopping = False
last_frame_at = None
last_capture_attempt = time.monotonic()

try:
	while True:
		ok, frame = capture.read()
		if ok:
			received_frames += 1
			last_frame_at = time.monotonic()
		else:
			frame = None
			now = time.monotonic()
			if now - last_capture_attempt >= 2.0:
				capture.release()
				capture = cv2.VideoCapture("tcp://{}:{}".format(host, VIDEO_PORT))
				capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
				capture.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 3000)
				capture.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 3000)
				last_capture_attempt = now

		now = time.monotonic()
		if now - frame_window_start >= 1.0:
			received_fps = received_frames / (now - frame_window_start)
			received_frames = 0
			frame_window_start = now

		if frame is None:
			frame = np.zeros((480, 640, 3), dtype=np.uint8)

		with telemetry_lock:
			current = dict(telemetry)
			telemetry_age = time.monotonic() - telemetry_received_at
		if not telemetry or telemetry_age > 6.0:
			telemetry_status = "Telemetry: stale"
		else:
			telemetry_status = "Telemetry: live"
		lines = [
			"Received FPS: %.1f" % received_fps,
			"Control RTT: %s" % ("%.1f ms" % latency_ms if latency_ms is not None else "timeout"),
			telemetry_status,
			"Stream: %s" % ("live" if last_frame_at and time.monotonic() - last_frame_at < 3.0 else "no recent frames"),
			"Pi CPU: %s" % ("%s%%" % current['cpu_percent'] if current.get('cpu_percent') is not None else "n/a"),
			"Pi RAM available: %s" % ("%s MB" % current['available_ram_mb'] if current.get('available_ram_mb') is not None else "n/a"),
			"Network RX/TX per 2s: %s / %s bytes" % (current.get('rx_bytes_per_2s', 'n/a'), current.get('tx_bytes_per_2s', 'n/a')),
			"Wi-Fi RSSI: %s" % ("%s dBm" % current['wifi_rssi_dbm'] if current.get('wifi_rssi_dbm') is not None else "n/a"),
			"Gateway: %s" % ("reachable" if current.get('wifi_gateway_reachable') else "unreachable"),
			"Wi-Fi reassociate attempts: %s" % current.get('wifi_reconnect_attempts', 0),
			"Wi-Fi state: %s" % current.get('wifi_status', {}).get('wpa_state', 'n/a'),
			"Wi-Fi SSID/BSSID: %s / %s" % (
				current.get('wifi_status', {}).get('ssid', 'n/a'),
				current.get('wifi_status', {}).get('bssid', 'n/a')
			),
			"Video TCP connections: %s" % current.get('video_tcp_connections', 'n/a'),
			"Target FPS: %s" % (current.get('target_fps', 'n/a')),
		]
		y = 28
		for line in lines:
			cv2.putText(frame, line, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3, cv2.LINE_AA)
			cv2.putText(frame, line, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
			y += 24
		cv2.imshow("Crawlspacebot", frame)
		key = cv2.waitKey(1) & 0xFF
		if key in (27, ord('q')):
			break
except KeyboardInterrupt:
	pass
finally:
	SendCommand('stop_motors', False)
	capture.release()
	cv2.destroyAllWindows()
