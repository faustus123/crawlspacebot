#!/usr/bin/env python3
#
#  Run this on the mac
#

import zmq
import time
import sys
import shlex
import subprocess
import hid
from datetime import datetime

host = "192.168.1.2"
CONTROL_PORT = 7141
VIDEO_PORT = 7140

if len(sys.argv) > 1:
	host = sys.argv[1]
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
message = SendCommand('start_video_stream')
print(message)

# Open video window to receive stream
time.sleep(2.0)
cmd = ('ffplay -loglevel info -i tcp://{}:{} '
	'-fflags nobuffer -flags low_delay -framedrop').format(host, VIDEO_PORT)
print('Launching video monitor:')
print('   ' + cmd)
try:
	video_stream_proc = subprocess.Popen(shlex.split(cmd))
except OSError as error:
	print('Unable to launch ffplay: {}'.format(error))
	video_stream_proc = None

def monitor_ffplay():
	global video_stream_proc
	while True:
		if video_stream_proc:
			if video_stream_proc.poll() is not None:
				print('ffplay exited (code {}). Restarting in 2 seconds...'.format(
					video_stream_proc.returncode))
				time.sleep(2)
				try:
					video_stream_proc = subprocess.Popen(shlex.split(cmd))
				except OSError as error:
					print('Unable to restart ffplay: {}'.format(error))
					video_stream_proc = None
		time.sleep(1)

threading.Thread(target=monitor_ffplay, daemon=True).start()

# Setup HID (game controller)
# Find Logitech device
vendor_id = 0x0
product_id = 0x0
gamepad = None
state = None
for d in hid.enumerate():
	if d['product_string'] == 'Logitech Dual Action':
		vendor_id  = int(d['vendor_id' ])
		product_id = int(d['product_id'])
		print('Found Logictech gamepad: vendor_id:0x%x product_id:0x%x' % (vendor_id, product_id))
		gamepad = hid.Device(vid=vendor_id, pid=product_id)
		gamepad.nonblocking = True
#		gamepad = hid.device()
#		gamepad.open(vendor_id, product_id)
#		gamepad.set_nonblocking(True)
if not gamepad:
	print('Unable to find gamepad!')
else:
	last_R3 = False
	last_L3 = False
	last_start = False
	while True:
		report = gamepad.read(512)
		if report:
			state = LogitechReportToState(report)
		else:
			#state = None
			time.sleep(0.050)
			#print('Unable to get controller state')
		if state:
			
			# Camera angle
			last_camera_angleV = camera_angleV
			last_camera_angleH = camera_angleH
			if state['dpad_up'   ]: camera_angleV -= 0.002
			if state['dpad_down' ]: camera_angleV += 0.002
			if state['dpad_left' ]: camera_angleH += 0.002
			if state['dpad_right']: camera_angleH -= 0.002
			camera_angleV = max(-1.0, min( camera_angleV, 1.0))
			camera_angleH = max(-1.0, min( camera_angleH, 1.0))
			if state['back']:
				# Remember current camera angles as "center"
				camera_angleV_center =  camera_angleV
				camera_angleH_center =  camera_angleH
			if (last_L3 != state['L3']) and (last_L3 == False):
				# Move camera angles to "center"
				camera_angleV = camera_angleV_center
				camera_angleH = camera_angleH_center
			last_L3 = state['L3']
			if (last_camera_angleV!=camera_angleV) or (last_camera_angleH!=camera_angleH):
				# Send command to robot iff camera angles have changed
				message = SendCommand('set_camera_angles %f %f' % (camera_angleH, camera_angleV), False)

			# Emergency pusher angle
			last_emergency_pusher_angle = emergency_pusher_angle
			if state['button_Y']: emergency_pusher_angle += 0.03
			if state['button_A']: emergency_pusher_angle -= 0.03
			emergency_pusher_angle = max(emergency_pusher_parked, min( emergency_pusher_angle, emergency_pusher_full))
			if last_emergency_pusher_angle != emergency_pusher_angle :
				message = SendCommand('set_emergency_pusher_angle %f' % (emergency_pusher_angle), False)
				time.sleep(0.020)
				if emergency_pusher_angle == emergency_pusher_parked:
					message = SendCommand('stop_emergency_pusher_servo', False)

			# Laser
			if state['button_B'] != laserOn :
				laserOn = state['button_B']
				if laserOn:
					message = SendCommand('set_laser_on', False)
				else:
					message = SendCommand('set_laser_off', False)
			
			# Headlight
			if (last_R3 != state['R3']) and (last_R3 == False):
				headlightOn = not headlightOn
				if headlightOn:
					message = SendCommand('set_headlight_on', False)
				else:
					message = SendCommand('set_headlight_off', False)
			last_R3 = state['R3']
			last_headlightPower = headlightPower
			if state['bumper_right']: headlightPower += 0.01
			if state['bumper_left' ]: headlightPower -= 0.01
			headlightPower = max(0.0, min( headlightPower, 1.0))
			if headlightPower != last_headlightPower:
				message = SendCommand('set_headlight_power %f' % headlightPower, False)
			
			# Tank treads
			last_treadL = treadL
			last_treadR = treadR
			treadL = -state['left_joy_V']
			treadR = -state['right_joy_V']
			
			# Deadband so wheels don't turn when joystick close to middle
			deadband = 0.1
			if abs(treadL) < deadband : treadL = 0.0
			if abs(treadR) < deadband : treadR = 0.0
			
			# Left trigger forces motors to sync so we go straight forward/backward
			if state['trigger_left']:
				asym = treadR
				treadR = treadL + asym
				treadL = treadL - asym
			
			# Right trigger goes at fast speed. Otherwise, go slow
			if not state['trigger_right']:
				treadR = treadR * 0.50
				treadL = treadL * 0.50
			
			# If tread power has changed since last time, send new values.
			time_since_last_move = (datetime.now() - last_move_command_send_time).total_seconds()
			tread_changed = (last_treadL != treadL) or (last_treadR != treadR)
			treads_stopped = treadL == 0.0 and treadR == 0.0
			treads_were_moving = last_treadL != 0.0 or last_treadR != 0.0
			if treads_stopped and treads_were_moving:
				last_move_command_send_time = datetime.now()
				message = SendCommand('stop_motors', False)
			elif (tread_changed and time_since_last_move >= 0.05) or (time_since_last_move >= 1.0):
				# If tread power for both is zero, tell PWM to stop
				# Otherwise send new motor values
				last_move_command_send_time = datetime.now()
				if (treadL==0.0) and (treadR==0.0):
					message = SendCommand('stop_motors', False)
				else:
					message = SendCommand('set_tread_power %f %f' % (treadL, treadR), False)

			# Stop all motors (stops sending PWM, motors will start as soon as new values sent)
			if state['button_X']:
				message = SendCommand('stop_camera_servos', False)
				message = SendCommand('stop_motors', False)

			# Cycle video quality once per button press.
			if state['start'] and not last_start:
				message = SendCommand('reset_tread_threads', False)
				print(message)
				message = SendCommand('change_video_mode')
				print(message)
			last_start = state['start']
				

			if message : print(message)
			message = None

# Close video monitor
if video_stream_proc:
	video_stream_proc.kill()
