import os, re, sys, json, argparse, subprocess, glob

CANVAS_W = 1920
CANVAS_H = 1080
FPS = 30

def get_dimensions(path):
    r = subprocess.run(["ffprobe","-v","error","-select_streams","v:0","-show_entries","stream=width,height","-of","csv=p=0",path],capture_output=True,text=True)
    try:
        w,h = r.stdout.strip().split(","); return int(w),int(h)
    except: return None,None

def get_audio_duration(path):
    r = subprocess.run(["ffprobe","-v","error","-show_entries","format=duration","-of","default=noprint_wrappers=1:nokey=1",path],capture_output=True,text=True)
    try: return float(r.stdout.strip())
    except: return 5.0

def is_story_panel(path):
    if os.path.getsize(path)/1024 < 30: return False
    try:
        from PIL import Image, ImageStat
        with Image.open(path) as img:
            w,h = img.size
            if w<150 or h<150: return False
            pixels = list(img.convert("RGB").resize((80,80)).getdata())
            black = sum(1 for r,g,b in pixels if r<40 and g<40 and b<40)
            white = sum(1 for r,g,b in pixels if r>215 and g>215 and b>215)
            if (black+white)/len(pixels) > 0.80: return False
            if sum(ImageStat.Stat(img.convert("RGB")).stddev)/3 < 10: return False
    except: pass
    return True

def build_scene(panel_path, audio_path, output_path, narration=""):
    w, h = get_dimensions(panel_path)
    duration = get_audio_duration(audio_path)
    aspect = (w/h) if w and h else 1.0
    timeout = int(duration * 6 + 120)

    if aspect < 0.75:
        # Portrait panel — scale width to canvas, then crop sections
        # Strategy: scale to canvas width, take top crop + bottom crop
        # then crossfade between them. Much faster than encoding full height.
        scale_h = min(int(h * CANVAS_W / w), CANVAS_H * 3)  # cap at 3x canvas height
        scroll = max(0, scale_h - CANVAS_H)
        # Use ffmpeg expr without quotes — use backslash escape for comma
        vf = f"scale={CANVAS_W}:{scale_h}:flags=bilinear,pad={CANVAS_W}:{scale_h}:0:0:black,crop={CANVAS_W}:{CANVAS_H}:0:min({scroll}*t/{duration}\\,{scroll}),setsar=1"
    elif aspect > 1.5:
        scale_w = int(w * CANVAS_H / h)
        x_off = max(0,(scale_w-CANVAS_W)//2)
        vf = f"scale={scale_w}:{CANVAS_H}:flags=bilinear,crop={CANVAS_W}:{CANVAS_H}:{x_off}:0,setsar=1"
    else:
        if aspect > CANVAS_W/CANVAS_H:
            vf = f"scale={CANVAS_W}:-2:flags=bilinear,crop={CANVAS_W}:{CANVAS_H}:0:(ih-{CANVAS_H})/2,setsar=1"
        else:
            vf = f"scale=-2:{CANVAS_H}:flags=bilinear,crop={CANVAS_W}:{CANVAS_H}:(iw-{CANVAS_W})/2:0,setsar=1"

    if narration:
        words=narration.split(); chunks=[]; chunk=[]
        for word in words:
            chunk.append(word)
            if len(chunk)>=6 or word.endswith(('.','!','?')):
                chunks.append(" ".join(chunk)); chunk=[]
        if chunk: chunks.append(" ".join(chunk))
        secs_per = duration/max(len(chunks),1)
        for i,text in enumerate(chunks):
            safe=text.replace("'","").replace(":","\\:").replace(",","\\,")
            vf+=f",drawtext=text='{safe}':fontsize=52:fontcolor=white:box=1:boxcolor=black@0.75:boxborderw=8:x=(w-text_w)/2:y=h-th-40:enable='between(t,{i*secs_per:.2f},{(i+1)*secs_per:.2f})'"

    cmd=["ffmpeg","-y","-loglevel","error",
         "-threads","2",
         "-loop","1","-i",panel_path,
         "-i",audio_path,
         "-vf",vf,
         "-map","0:v","-map","1:a",
         "-c:v","libx264","-preset","ultrafast","-crf","28",
         "-c:a","aac","-b:a","128k",
         "-t",str(duration),
         "-pix_fmt","yuv420p","-r",str(FPS),
         "-shortest",output_path]
    print(f"    vf: {vf[:100]}...")
    r=subprocess.run(cmd,capture_output=True,text=True,timeout=timeout)
    if r.returncode!=0: print(f"  ffmpeg error: {r.stderr[-300:]}"); return None
    return output_path

def concat_scenes(scene_paths, music_path, output_path):
    list_path="/tmp/concat_list.txt"
    with open(list_path,"w") as f:
        for p in scene_paths: f.write(f"file '{p}'\n")
    combined="/tmp/combined.mp4"
    r=subprocess.run(["ffmpeg","-y","-loglevel","error","-f","concat","-safe","0","-i",list_path,"-c","copy",combined],capture_output=True,text=True,timeout=600)
    if r.returncode!=0: print(f"Concat error: {r.stderr[-200:]}"); return None
    if music_path and os.path.exists(music_path):
        r=subprocess.run(["ffmpeg","-y","-loglevel","error","-i",combined,"-stream_loop","-1","-i",music_path,"-filter_complex","[0:a]volume=1.0[n];[1:a]volume=0.10[m];[n][m]amix=inputs=2:duration=first[aout]","-map","0:v","-map","[aout]","-c:v","copy","-c:a","aac","-b:a","128k","-shortest",output_path],capture_output=True,text=True,timeout=600)
        if r.returncode==0: return output_path
    os.rename(combined,output_path); return output_path

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--run_id",required=True)
    parser.add_argument("--manhwa",required=True)
    parser.add_argument("--chapter",required=True)
    args=parser.parse_args()
    assets_dir="render_assets"; output_dir="output"
    os.makedirs(output_dir,exist_ok=True)
    scenes_dir=os.path.join(output_dir,"scenes"); os.makedirs(scenes_dir,exist_ok=True)
    manhwa_safe=re.sub(r"[^a-zA-Z0-9_]","_",args.manhwa)
    ch=int(args.chapter)
    panel_dir=os.path.join(assets_dir,"panels",manhwa_safe,f"ch{ch:03d}")
    if not os.path.isdir(panel_dir): print(f"Panel dir not found: {panel_dir}"); sys.exit(1)
    panels=sorted([os.path.join(panel_dir,f) for f in os.listdir(panel_dir) if f.lower().endswith((".jpg",".jpeg",".png",".webp"))])
    panels=[p for p in panels if is_story_panel(p)]
    print(f"Found {len(panels)} story panels")
    audio_dir=os.path.join(assets_dir,"audio")
    audio_files=sorted([os.path.join(audio_dir,f) for f in os.listdir(audio_dir) if f.endswith(".wav") and os.path.getsize(os.path.join(audio_dir,f))>10000])
    print(f"Found {len(audio_files)} audio files")
    if not audio_files: print("No audio files"); sys.exit(1)
    narration_file=os.path.join(assets_dir,"narrations.json")
    narrations=json.load(open(narration_file)) if os.path.exists(narration_file) else {}
    scene_videos=[]
    for i,audio_path in enumerate(audio_files):
        panel_path=panels[i%len(panels)] if panels else None
        if not panel_path: continue
        narration=narrations.get(str(i),"")
        scene_out=os.path.join(scenes_dir,f"scene_{i:02d}.mp4")
        print(f"  Scene {i+1}/{len(audio_files)}: {os.path.basename(panel_path)} ({get_audio_duration(audio_path):.0f}s)...")
        result=build_scene(panel_path,audio_path,scene_out,narration)
        if result: scene_videos.append(result); print("    OK")
        else: print("    FAILED — skipping")
    if not scene_videos: print("No scenes rendered"); sys.exit(1)
    music_files=glob.glob(os.path.join(assets_dir,"music","*.mp3"))
    music_path=music_files[0] if music_files else None
    final_path=os.path.join(output_dir,f"{args.run_id}_final.mp4")
    print(f"Concatenating {len(scene_videos)} scenes...")
    result=concat_scenes(scene_videos,music_path,final_path)
    if result:
        mb=os.path.getsize(result)/(1024*1024)
        print(f"Done: {result} ({mb:.1f}MB)")
    else: print("Render failed"); sys.exit(1)

if __name__=="__main__": main()
