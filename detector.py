import cv2
import numpy as np
import time
import json
from ultralytics import YOLO


def run_detector(detection_queue, stop_event, model_path="best.pt"):
    """
    Runs YOLO detection in a separate process.
    Sends detection events (dicts) to detection_queue.
    Stops when stop_event is set.
    """
    model = YOLO(model_path)
    class_names = model.names

    np.random.seed(42)
    colors = {
        cid: tuple(map(int, np.random.randint(50, 256, 3)))
        for cid in class_names
    }

    FRAME_WIDTH, FRAME_HEIGHT = 640, 480
    url = "http://10.149.148.221:8080/video"
    cap = cv2.VideoCapture(0)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, FRAME_WIDTH)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, FRAME_HEIGHT)

    if not cap.isOpened():
        print("[DETECTOR] Camera not available!")
        return

    cv2.namedWindow("IMAGE CONTROLS")
    cv2.createTrackbar("Confidence %", "IMAGE CONTROLS", 50, 100, lambda x: None)
    cv2.createTrackbar("IoU %", "IMAGE CONTROLS", 45, 100, lambda x: None)
    cv2.createTrackbar("Brightness", "IMAGE CONTROLS", 100, 200, lambda x: None)
    cv2.createTrackbar("Contrast", "IMAGE CONTROLS", 100, 200, lambda x: None)
    cv2.createTrackbar("Hue", "IMAGE CONTROLS", 90, 180, lambda x: None)

    def adjust_image(frame, brightness, contrast, hue):
        brightness_value = brightness - 100
        contrast_value = contrast / 100.0
        adjusted = cv2.convertScaleAbs(frame, alpha=contrast_value, beta=brightness_value)
        hsv = cv2.cvtColor(adjusted, cv2.COLOR_BGR2HSV)
        hsv[:, :, 0] = (hsv[:, :, 0].astype(np.int16) + (hue - 90)) % 180
        return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

    prev_time = time.time()
    last_sent = {}  # class -> last sent timestamp (debounce)

    while not stop_event.is_set():
        ret, frame = cap.read()
        if not ret:
            print("[DETECTOR] Unable to read camera!")
            break

        frame = cv2.resize(frame, (FRAME_WIDTH, FRAME_HEIGHT))

        confidence = cv2.getTrackbarPos("Confidence %", "IMAGE CONTROLS") / 100.0
        iou = cv2.getTrackbarPos("IoU %", "IMAGE CONTROLS") / 100.0
        brightness = cv2.getTrackbarPos("Brightness", "IMAGE CONTROLS")
        contrast = cv2.getTrackbarPos("Contrast", "IMAGE CONTROLS")
        hue = cv2.getTrackbarPos("Hue", "IMAGE CONTROLS")

        processed_frame = adjust_image(frame, brightness, contrast, hue)

        results = model.predict(
            source=processed_frame,
            conf=max(confidence, 0.01),
            iou=max(iou, 0.01),
            imgsz=640,
            verbose=False,
        )
        result = results[0]

        detection_count = 0
        now = time.time()

        if result.boxes is not None:
            for box in result.boxes:
                x1, y1, x2, y2 = map(int, box.xyxy[0].tolist())
                class_id = int(box.cls[0])
                score = float(box.conf[0])
                class_name = class_names[class_id]
                color = colors[class_id]
                label = f"{class_name}: {score:.2f}"
                detection_count += 1

                # Debounce: send each class at most once per 3 seconds
                if now - last_sent.get(class_name, 0) > 3.0:
                    last_sent[class_name] = now
                    try:
                        detection_queue.put_nowait({
                            "class_name": class_name,
                            "confidence": score,
                            "timestamp": now,
                        })
                    except Exception:
                        pass

                cv2.rectangle(processed_frame, (x1, y1), (x2, y2), color, 2)
                (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 2)
                label_y = max(y1, th + 10)
                cv2.rectangle(processed_frame, (x1, label_y - th - 10),
                              (x1 + tw + 8, label_y), color, -1)
                cv2.putText(processed_frame, label, (x1 + 4, label_y - 5),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 2)

        current_time = time.time()
        fps = 1.0 / max(current_time - prev_time, 1e-6)
        prev_time = current_time

        cv2.putText(processed_frame, f"FPS: {fps:.1f}", (10, 25),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
        cv2.putText(processed_frame, f"Confidence: {confidence:.2f}", (10, 50),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 2)
        cv2.putText(processed_frame, f"Objects Detected: {detection_count}", (10, 75),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 2)
        cv2.putText(processed_frame, "Press Q to Exit", (10, 105),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)

        cv2.imshow("YOLO26 CUSTOM OBJECT DETECTION", processed_frame)

        key = cv2.waitKey(1) & 0xFF
        if key == ord('q'):
            stop_event.set()
            break

    cap.release()
    cv2.destroyAllWindows()
    print("[DETECTOR] Stopped.")