import csv, os, shutil, subprocess, sys

ROOT="/tmp/ia_p2suite"
BIN=os.environ.get("BIN","/tmp/ia_event_detector_p2f")
HEADER=["requestedTime","actualTime","pairKey","status","idA","idB","normDistance",
        "minBodyJointNorm","minBodyJointPair","qualityA","qualityB","proximityCandidate"]
WHEADER=["windowIndex","pairKey","startRequested","endRequested","windowSeconds",
         "windowExpectedFrames","pairFrames","pairCoverage","dataInsufficient"]
OHEADER=["windowIndex","startRequested","endRequested","expectedFrames","okFramesTotal",
         "coverageOverall","groupCount","multiPairWindow"]

def pt(t,d,q=0.8,pair="1-2",prox="true",act=None):
    a,b=pair.split("-")
    at=t if act is None else act
    return [f"{t:.3f}",f"{at:.3f}",pair,"ok",a,b,"2.0000",f"{d:.4f}","leftWrist|rightHip",
            f"{q:.4f}",f"{q:.4f}",prox]
def gap(t,status="gap_single"):
    return [f"{t:.3f}",f"{t:.3f}","",status,"","","","","","","",""]

def build(name,rows,pairs=("1-2",),coverage=1.0):
    d=os.path.join(ROOT,name); os.makedirs(d,exist_ok=True)
    with open(f"{d}/frames.csv","w",newline="",encoding="utf-8") as f:
        w=csv.writer(f); w.writerow(HEADER); w.writerows(rows)
    end=max(float(r[0]) for r in rows)+0.25
    n=max(1,int(round(end/0.25)))
    with open(f"{d}/windows.csv","w",newline="",encoding="utf-8") as f:
        w=csv.writer(f); w.writerow(WHEADER)
        for i,p in enumerate(pairs):
            w.writerow([i,p,"0.000",f"{end:.3f}","1.0",str(n),str(n),f"{coverage:.3f}","false"])
    with open(f"{d}/windows_overview.csv","w",newline="",encoding="utf-8") as f:
        w=csv.writer(f); w.writerow(OHEADER)
        w.writerow(["0","0.000",f"{end:.3f}",str(n),str(n),f"{coverage:.3f}",str(len(pairs)),"false"])
    return d

def run(name):
    d=os.path.join(ROOT,name); out=os.path.join(ROOT,name+"_out")
    r=subprocess.run([BIN,d,out],capture_output=True,text=True)
    rows=[]
    p=f"{out}/events_p2.csv"
    if os.path.exists(p):
        with open(p,encoding="utf-8") as f: rows=list(csv.DictReader(f))
    return r,rows

E=lambda t,q=0.8,pair="1-2",act=None: pt(t,0.05,q,pair,"true",act)
Cq=lambda t,pair="1-2": pt(t,0.08,0.2,pair)
H=lambda t,pair="1-2": pt(t,0.12,0.8,pair)
F=lambda t,d=0.30,pair="1-2": pt(t,d,0.8,pair)
# P1-03 专用：normDistance 可变的点（approach/separation 判定用的是 normDistance，不是 minBodyJointNorm）
def ap(t,dist,pair="1-2",act=None):
    a,b=pair.split("-")
    at=t if act is None else act
    return [f"{t:.3f}",f"{at:.3f}",pair,"ok",a,b,f"{dist:.4f}","0.5000","leftWrist|rightHip",
            "0.8000","0.8000","false"]

def contact(rows): return [r for r in rows if r["eventType"] in
    ("possible_contact","sustained_proximity_candidate","proximity_candidate_ended")]
def p1rows(rows): return [r for r in rows if r["eventType"] in
    ("approach","proximity_candidate","separation")]
def near(a,b,tol=0.01): return abs(float(a)-float(b))<=tol

CASES={}
CASES["S1"]=([E(0),E(.25),E(.5),gap(.75)],("1-2",),1.0)
CASES["S2"]=([E(i*0.25) for i in range(5)],("1-2",),1.0)
CASES["S3"]=([E(0),E(.25),E(.5),E(.75),F(1.0),F(1.25),E(1.5),E(1.75),E(2.0),F(2.25),F(2.5)],("1-2",),1.0)
CASES["S4"]=([E(i*0.25) for i in range(6)]+[F(1.5),F(1.75)],("1-2",),1.0)
CASES["S5"]=([E(0),E(.25),E(.5),E(.75),F(1.0),gap(1.25)],("1-2",),1.0)
CASES["S6"]=([E(0),E(.25),E(.5),E(1.20),E(1.45)],("1-2",),1.0)
CASES["S7"]=([E(0),E(.25),E(.5),pt(.75,0.05,0.8,"1-3"),pt(1.0,0.05,0.8,"1-3"),pt(1.25,0.05,0.8,"1-3")],("1-2","1-3"),1.0)
CASES["S9"]=([E(0),E(.25),E(.5),Cq(.75),Cq(1.0),Cq(1.25)],("1-2",),0.2)
CASES["S13"]=([E(0),E(.25),E(.5),Cq(.75),Cq(1.0),Cq(1.25),E(1.5),E(1.75)],("1-2",),1.0)
CASES["S14"]=([E(i*0.25) for i in range(6)]+[F(1.5,0.18),F(1.75,0.18),F(2.0),F(2.25)],("1-2",),1.0)
CASES["S15"]=([E(0),E(.25),gap(.5)],("1-2",),1.0)
CASES["S16"]=([E(i*0.25) for i in range(5)]+[F(1.25,0.18),F(1.5,0.18),F(1.75),F(2.0),E(2.25),E(2.5),E(2.75)],("1-2",),1.0)
CASES["S17"]=([E(0),E(.25),E(.5),H(.75),H(1.0),F(1.25),F(1.5)],("1-2",),1.0)
CASES["S18"]=([E(i*0.25) for i in range(6)]+[F(1.5,0.30),F(1.75,0.18),F(2.0),F(2.25)],("1-2",),1.0)
CASES["S18b"]=([E(i*0.25) for i in range(6)]+[F(1.5,0.18),F(1.75,0.30),F(2.0,0.30)],("1-2",),1.0)
CASES["S21"]=([E(0),E(.19),E(.38),E(.57)],("1-2",),1.0)
# S23：P1 连续计数跨中断残留（修复 B 的定向回归）
CASES["S23"]=([E(0),E(.25),gap(.5),E(.75),E(1.0),E(1.25)],("1-2",),1.0)
# S24/S25：previousRow 与"全局倒序丢弃"路径
CASES["S24"]=([E(0),E(.25),E(.5),pt(.25,0.05,0.8,"1-3"),
              pt(.75,0.05,0.8,"1-3"),pt(1.0,0.05,0.8,"1-3"),pt(1.25,0.05,0.8,"1-3")],("1-2","1-3"),1.0)
CASES["S25"]=([E(0),E(.25),E(.5),pt(.25,0.05,0.8,"1-2"),pt(.75,0.05,0.8,"1-2"),pt(1.0,0.05,0.8,"1-2")],("1-2",),1.0)
# S22：previousRow 原始行邻接（重复行后切换 pair）
CASES["S22"]=([E(0),E(.25),E(.5),pt(.55,0.05,0.8,"1-2",act=.55),
              pt(.75,0.05,0.8,"1-3"),pt(1.0,0.05,0.8,"1-3"),pt(1.25,0.05,0.8,"1-3")],("1-2","1-3"),1.0)

# ---- P2-01：ended 实际时间跨度门槛（init 路径：两个确认点先后到达）----
E5=lambda: [E(i*0.25) for i in range(5)]          # 0.00~1.00，第 5 点升级
CASES["S26"]=(E5()+[F(1.13),F(1.26)], ("1-2",),1.0)                   # 跨度 0.13 < 0.20 -> 不得产出
CASES["S27"]=(E5()+[F(1.13),F(1.33)], ("1-2",),1.0)                   # 跨度 0.20 -> 允许
CASES["S28"]=(E5()+[F(1.13),F(1.43)], ("1-2",),1.0)                   # 跨度 0.30 -> 允许
# ---- P2-01：advance 路径（init 因跨度不足只开 count=1，锚在 1.26）----
CASES["S29"]=(E5()+[F(1.13),F(1.26),F(1.39),F(1.52)], ("1-2",),1.0)   # 1.39 时跨度 0.13 不产出；1.52 时 0.26 -> 产出
CASES["S30"]=(E5()+[F(1.13),F(1.26),F(1.46)], ("1-2",),1.0)           # 跨度 0.20 -> 允许
CASES["S31"]=(E5()+[F(1.13),F(1.26),F(1.56)], ("1-2",),1.0)           # 跨度 0.30 -> 允许
# ---- P2-02：退出失败原因汇总（distance 与 proximity 各在一点出现）----
CASES["S32"]=(E5()+[pt(1.13,0.30,0.8,"1-2","true"), pt(1.26,0.10,0.8,"1-2","false")], ("1-2",),1.0)
CASES["S33"]=(E5()+[pt(1.13,0.10,0.8,"1-2","false"), pt(1.26,0.30,0.8,"1-2","true")], ("1-2",),1.0)

# ---- P1-03：pairChanged 跨片段拼接（1-2 -> 1-3 -> 1-2）----
# P103A：两段各 2 点，各自单独都凑不满 3 点窗口；回来时距该 pair 最后一点 0.35s（<0.375 不触发 timeGap）
CASES["P103A"]=([ap(0.000,2.00),ap(0.200,1.70),ap(0.350,2.00,"1-3"),
                 ap(0.550,1.40),ap(0.750,1.10)], ("1-2","1-3"),1.0)
# P103B：同一 pair 连续 4 点，不得被误重置
CASES["P103B"]=([ap(0.000,2.00),ap(0.200,1.70),ap(0.400,1.40),ap(0.600,1.10)], ("1-2",),1.0)
# P103C：切换后新 pair 用自己 3 点独立成事件，不继承旧 pair
CASES["P103C"]=([ap(0.000,2.00),ap(0.200,1.70),
                 ap(0.350,2.00,"1-3"),ap(0.550,1.70,"1-3"),ap(0.750,1.40,"1-3")], ("1-2","1-3"),1.0)
# P103D：旧 pair 已激活的事件必须以 pairChanged 合法关闭且区间不被修复改动
CASES["P103D"]=([ap(0.000,2.00),ap(0.200,1.70),ap(0.400,1.40),ap(0.600,1.10),
                 ap(0.800,2.00,"1-3")], ("1-2","1-3"),1.0)
# P103E：新旧片段都会成事件，但起点必须落在新片段（0.550），不得回溯到 0.000
CASES["P103E"]=([ap(0.000,2.00),ap(0.200,1.70),ap(0.350,2.00,"1-3"),
                 ap(0.550,1.60),ap(0.750,1.30),ap(0.950,1.00)], ("1-2","1-3"),1.0)
# P103F：pairChanged 后新片段首点 actualTime 正向、但 delta=0.10 < 0.125 -> 必须接受（不是重复帧），并参与新片段事件
CASES["P103F"]=([ap(0.000,2.00),ap(0.200,1.70),ap(0.250,2.00,"1-3"),
                 ap(0.300,1.60),ap(0.500,1.30),ap(0.700,1.00)], ("1-2","1-3"),1.0)
# P103G：pairChanged 后新片段首点 actualTime 倒序（0.250 <= 0.300），requestedTime 递增也不能接受
# 段1 内部 Δ=0.30 < 0.375，不触发 timeGap，确保只测 pairChanged 之后的倒序保护
CASES["P103G"]=([ap(0.000,2.00),ap(0.300,1.70),ap(0.450,2.00,"1-3"),
                 ap(0.500,1.40,act=0.250)], ("1-2","1-3"),1.0)

for k,(rows,pairs,cov) in CASES.items(): build(k,rows,pairs,cov)

# S26 输出目录预清理：保证读到的 events_p2.csv 只可能由本次运行产生，排除上一次运行/其他用例的残留
S26_OUT=os.path.join(ROOT,"S26_out")
if os.path.isdir(S26_OUT): shutil.rmtree(S26_OUT)

fails=[]; lines=[]

def ck(case,name,cond,detail=""):
    tag=f"{case}:{name}"
    if cond: lines.append(f"PASS {tag}")
    else:
        fails.append(tag); lines.append(f"FAIL {tag} {detail}")

for case in CASES:
    r,rows=run(case)
    c=contact(rows)
    ck(case,"exit0",r.returncode==0,r.stderr[:80])
    ck(case,"consistency","p2ConsistencyOK=true" in r.stdout)
    if case=="S1":
        ck(case,"一条possible",len(c)==1 and c[0]["eventType"]=="possible_contact")
        ck(case,"gap关闭",c[0]["closeReason"]=="gap")
        ck(case,"end=0.50",near(c[0]["endActualTime"],0.50))
        ck(case,"中断无退出证据",c[0]["exitConfirmFrames"]=="0" and c[0]["exitReason"]=="")
    elif case=="S2":
        p=[x for x in c if x["eventType"]=="possible_contact"]
        s=[x for x in c if x["eventType"]=="sustained_proximity_candidate"]
        ck(case,"升级",len(p)==1 and p[0]["closeReason"]=="upgraded" and p[0]["isStageRecord"]=="true")
        ck(case,"possible end=0.75",near(p[0]["endActualTime"],0.75))
        ck(case,"possible frames=4",p[0]["frames"]=="4")
        ck(case,"sustained parent",len(s)==1 and s[0]["parentEventId"]==p[0]["eventId"])
        ck(case,"sustained end=1.00",near(s[0]["endActualTime"],1.00))
    elif case=="S3":
        ck(case,"两条possible",len(c)==2 and all(x["eventType"]=="possible_contact" for x in c))
        ck(case,"均threshold",[x["closeReason"] for x in c]==["threshold","threshold"])
        ck(case,"结束点",near(c[0]["endActualTime"],0.75) and near(c[1]["endActualTime"],2.00))
        ck(case,"无ended",not any(x["eventType"]=="proximity_candidate_ended" for x in rows))
        ck(case,"退出证据存在",c[0]["exitConfirmFrames"]=="2" and c[0]["exitReason"]=="distance")
    elif case=="S4":
        s=[x for x in c if x["eventType"]=="sustained_proximity_candidate"]
        e=[x for x in c if x["eventType"]=="proximity_candidate_ended"]
        ck(case,"sustained end=1.25",len(s)==1 and near(s[0]["endActualTime"],1.25))
        ck(case,"ended 立即产出",len(e)==1 and near(e[0]["startActualTime"],1.50) and near(e[0]["endActualTime"],1.75))
        ck(case,"ended parent",e and e[0]["parentEventId"]==s[0]["eventId"])
    elif case=="S5":
        ck(case,"gap关闭",len(c)==1 and c[0]["closeReason"]=="gap" and near(c[0]["endActualTime"],0.75))
        ck(case,"无ended",not any(x["eventType"]=="proximity_candidate_ended" for x in rows))
    elif case=="S6":
        ck(case,"timeGap",len(c)==1 and c[0]["closeReason"]=="timeGap" and near(c[0]["endActualTime"],0.50))
        ck(case,"gapSplits=0","gapSplits=0" in r.stdout)
    elif case=="S7":
        a=[x for x in c if x["pairKey"]=="1-2"]; b=[x for x in c if x["pairKey"]=="1-3"]
        ck(case,"旧pair pairChanged",len(a)==1 and a[0]["closeReason"]=="pairChanged")
        ck(case,"新pair独立",len(b)==1 and b[0]["closeReason"]=="dataEnd")
        ck(case,"无跨pair父引用",all(x["parentEventId"]=="" for x in a+b))
    elif case=="S9":
        ck(case,"不升级",len(c)==1 and c[0]["eventType"]=="possible_contact")
        ck(case,"不关闭",c[0]["closeReason"]=="dataEnd")
        ck(case,"low+degraded",c[0]["dataQualityLevel"]=="low" and c[0]["degradedGeometryPoints"]=="3")
    elif case=="S13":
        p=[x for x in c if x["eventType"]=="possible_contact"]
        s=[x for x in c if x["eventType"]=="sustained_proximity_candidate"]
        ck(case,"恢复后升级",len(p)==1 and p[0]["closeReason"]=="upgraded")
        ck(case,"起点不重置",near(s[0]["startActualTime"],0.0) and near(p[0]["startActualTime"],0.0))
        ck(case,"possible end=1.25",near(p[0]["endActualTime"],1.25))
        ck(case,"degraded=3",p[0]["degradedGeometryPoints"]=="3")
    elif case=="S14":
        e=[x for x in c if x["eventType"]=="proximity_candidate_ended"]
        ck(case,"观察窗产出",len(e)==1 and near(e[0]["startActualTime"],2.00) and near(e[0]["endActualTime"],2.25))
    elif case=="S15":
        ck(case,"无接触记录",len(c)==0)
    elif case=="S16":
        ck(case,"四条",len(c)==4)
        ck(case,"新链 start=2.25",any(x["eventType"]=="possible_contact" and near(x["startActualTime"],2.25) for x in c))
        ck(case,"ended 1.75-2.00",any(x["eventType"]=="proximity_candidate_ended" and near(x["startActualTime"],1.75) for x in c))
    elif case=="S17":
        ck(case,"迟滞不关闭",len(c)==1 and c[0]["closeReason"]=="threshold")
        ck(case,"end落在迟滞区",near(c[0]["endActualTime"],1.00))
        ck(case,"frames=5",c[0]["frames"]=="5")
        ck(case,"无ended",not any(x["eventType"]=="proximity_candidate_ended" for x in rows))
    elif case=="S18":
        e=[x for x in c if x["eventType"]=="proximity_candidate_ended"]
        ck(case,"不采用首个确认点",len(e)==1 and near(e[0]["startActualTime"],2.00))
    elif case=="S18b":
        e=[x for x in c if x["eventType"]=="proximity_candidate_ended"]
        ck(case,"count=1分支",len(e)==1 and near(e[0]["startActualTime"],1.75) and near(e[0]["endActualTime"],2.00))
    elif case=="S21":
        ck(case,"四点才创建",len(c)==1 and near(c[0]["startActualTime"],0.0) and near(c[0]["endActualTime"],0.57))
        ck(case,"未升级",c[0]["eventType"]=="possible_contact")
    elif case=="S22":
        a=[x for x in contact(rows) if x["pairKey"]=="1-2" and x["eventType"]=="possible_contact"]
        b=[x for x in contact(rows) if x["pairKey"]=="1-3"]
        ck(case,"重复行后仍按邻接判pairChanged",len(a)==1 and a[0]["closeReason"]=="pairChanged")
        ck(case,"重复行未污染新pair",len(b)==1 and b[0]["closeReason"]=="dataEnd")
        ck(case,"duplicatesDropped=1","duplicatesDropped=1" in r.stdout)
    elif case=="S24":
        a=[x for x in contact(rows) if x["pairKey"]=="1-2"]
        b=[x for x in contact(rows) if x["pairKey"]=="1-3"]
        ck(case,"倒序行不计入邻接",len(a)==1 and a[0]["closeReason"]=="pairChanged")
        ck(case,"倒序行不破新pair",len(b)==1 and b[0]["closeReason"]=="dataEnd")
        ck(case,"outOfOrderDropped=1","outOfOrderDropped=1" in r.stdout)
        ck(case,"旧pair区间不变",near(a[0]["endActualTime"],0.50))
    elif case=="S25":
        ck(case,"同pair倒序不破链",any(x["eventType"]=="sustained_proximity_candidate" for x in c))
        ck(case,"outOfOrderDropped=1","outOfOrderDropped=1" in r.stdout)
    elif case=="S23":
        p1=[x for x in p1rows(rows) if x["eventType"]=="proximity_candidate"]
        ck(case,"P1 不跨 gap 拼事件",len(p1)==1 and near(p1[0]["startActualTime"],0.75),str([(x["startActualTime"],x["endActualTime"]) for x in p1]))
    elif case in ("S26","S27","S28","S29","S30","S31"):
        e=[x for x in c if x["eventType"]=="proximity_candidate_ended"]
        exp={"S26":None,"S27":(1.13,1.33),"S28":(1.13,1.43),
             "S29":(1.26,1.52),"S30":(1.26,1.46),"S31":(1.26,1.56)}[case]
        if exp is None:
            ck(case,"跨度不足不产出 ended",len(e)==0,f"got {len(e)}")
            if case=="S26":
                # ---- S26 补强（P2-01 定向回归的前置条件）----
                # 原断言只证明"没有 ended"，若整条阶段链未能建立 sustained，
                # 同样会因为没有 ended 而通过。故必须先证明 sustained 确实存在，
                # 再证明 ended 不存在，并在同一份输出内做归属与计数交叉校验。
                p=[x for x in c if x["eventType"]=="possible_contact"]
                s=[x for x in c if x["eventType"]=="sustained_proximity_candidate"]
                ck(case,"前置:sustained 已建立",len(s)==1,f"got {len(s)}")
                ck(case,"前置:possible 阶段记录存在",
                   len(p)==1 and p[0]["isStageRecord"]=="true" and p[0]["closeReason"]=="upgraded",
                   str([(x["closeReason"],x["isStageRecord"]) for x in p]))
                if s and p:
                    # 归属校验：区间/帧数/pair/父事件必须与 S26 自身输入（0.00~1.00 五帧）吻合
                    ck(case,"possible 归属本用例 pair",p[0]["pairKey"]=="1-2",p[0]["pairKey"])
                    ck(case,"sustained 归属本用例 pair",s[0]["pairKey"]=="1-2",s[0]["pairKey"])
                    ck(case,"sustained 区间=本用例 0.00~1.00",
                       near(s[0]["startActualTime"],0.00) and near(s[0]["endActualTime"],1.00),
                       f"{s[0]['startActualTime']}~{s[0]['endActualTime']}")
                    ck(case,"sustained frames=5",s[0]["frames"]=="5",s[0]["frames"])
                    ck(case,"sustained 父事件=本用例 possible",
                       s[0]["parentEventId"]==p[0]["eventId"],
                       f"parent={s[0]['parentEventId']} possible={p[0]['eventId']}")
                    # 退出证据必须真实产生（2 个确认点均为 distance 失败），否则测不到 0.20s 门槛
                    ck(case,"退出确认点已成立",
                       s[0]["exitConfirmFrames"]=="2" and s[0]["exitReason"]=="distance",
                       f"{s[0]['exitConfirmFrames']}/{s[0]['exitReason']}")
                ck(case,"pair 1-2 无 ended",
                   len([x for x in c if x["eventType"]=="proximity_candidate_ended" and x["pairKey"]=="1-2"])==0,
                   str([(x["pairKey"],x["startActualTime"]) for x in e]))
                # 输出溯源：运行前已删除 S26_OUT，此处确认文件被本次运行重新写出，并与 stdout 计数交叉验证
                f26=os.path.join(ROOT,"S26_out","events_p2.csv")
                ck(case,"输出文件存在",os.path.exists(f26),f26)
                ck(case,"stdout 计数与 CSV 一致",
                   "sustained_proximity_candidate=1" in r.stdout and "p2Ended=0" in r.stdout,
                   r.stdout.split("p2EventsTotal=")[-1].split("\n")[0][:90] if "p2EventsTotal=" in r.stdout else "no p2EventsTotal")
        else:
            ok = len(e)==1 and near(e[0]["startActualTime"],exp[0]) and near(e[0]["endActualTime"],exp[1])
            ck(case,f"ended 区间应为 {exp}",ok,
               str([(x["startActualTime"],x["endActualTime"]) for x in e]))
            if e:
                span=float(e[0]["endActualTime"])-float(e[0]["startActualTime"])
                ck(case,"跨度 >= 0.20",span>=0.20-1e-6,f"span={span}")
    elif case in ("S32","S33"):
        s_rows=[x for x in c if x["eventType"]=="sustained_proximity_candidate"]
        ck(case,"sustained 存在",len(s_rows)==1)
        if s_rows:
            ck(case,"failures 汇总 distance|proximity",
               s_rows[0]["exitFailures"]=="distance|proximity", s_rows[0]["exitFailures"])
            ck(case,"reason=distance",s_rows[0]["exitReason"]=="distance", s_rows[0]["exitReason"])
    elif case in ("P103A","P103B","P103C","P103D","P103E","P103F","P103G"):
        a=[x for x in p1rows(rows) if x["eventType"]=="approach"]
        sp=[x for x in p1rows(rows) if x["eventType"]=="separation"]
        rng=lambda xs: str([(x["pairKey"],x["startActualTime"],x["endActualTime"],x["frames"]) for x in xs])
        if case=="P103A":
            # 核心：两段各 2 点，任一段单独都不足 3 点；跨 1-3 中断不得拼出 approach
            ck(case,"不跨中断拼 approach",len(a)==0,rng(a))
            ck(case,"不跨中断拼 separation",len(sp)==0,rng(sp))
            ck(case,"无任何 P1 事件","eventsTotal=0" in r.stdout,r.stdout.split("\n")[3][:60])
            ck(case,"5 点全部被接受（未靠丢点规避）","rowsAccepted=5" in r.stdout,r.stdout.split("\n")[2][:60])
            ck(case,"pairChanged 计数未虚增","pairChangedClosedEvents=0" in r.stdout,r.stdout.split("\n")[3][:60])
        elif case=="P103B":
            ck(case,"同 pair 连续仍成事件",len(a)==1 and a[0]["pairKey"]=="1-2",rng(a))
            ck(case,"起点 0.000 终点 0.600",
               bool(a) and near(a[0]["startActualTime"],0.000) and near(a[0]["endActualTime"],0.600),rng(a))
            ck(case,"frames=4",bool(a) and a[0]["frames"]=="4",rng(a))
        elif case=="P103C":
            b=[x for x in a if x["pairKey"]=="1-3"]
            ck(case,"新 pair 自行成事件",len(b)==1,rng(a))
            ck(case,"新区间 0.350~0.750",
               bool(b) and near(b[0]["startActualTime"],0.350) and near(b[0]["endActualTime"],0.750),rng(b))
            ck(case,"frames=3",bool(b) and b[0]["frames"]=="3",rng(b))
            ck(case,"旧 pair 无事件",len([x for x in a if x["pairKey"]=="1-2"])==0,rng(a))
        elif case=="P103D":
            ck(case,"旧 pair 事件保留",len(a)==1 and a[0]["pairKey"]=="1-2",rng(a))
            ck(case,"按 pairChanged 关闭",bool(a) and a[0]["closeReason"]=="pairChanged",rng(a))
            ck(case,"区间 0.000~0.600",
               bool(a) and near(a[0]["startActualTime"],0.000) and near(a[0]["endActualTime"],0.600),rng(a))
            ck(case,"pairChangedClosedEvents=1","pairChangedClosedEvents=1" in r.stdout,r.stdout.split("\n")[3][:60])
        elif case=="P103E":
            ck(case,"新片段自成事件",len(a)==1 and a[0]["pairKey"]=="1-2",rng(a))
            ck(case,"起点来自新片段 0.550",bool(a) and near(a[0]["startActualTime"],0.550),rng(a))
            ck(case,"终点 0.950 / frames=3",
               bool(a) and near(a[0]["endActualTime"],0.950) and a[0]["frames"]=="3",rng(a))
        elif case=="P103F":
            # 新片段首点 delta=0.10 < 0.125：必须作为新片段首点接受，不得按重复帧丢弃
            ck(case,"新片段首点被接受",'rowsAccepted=6' in r.stdout and 'duplicatesDropped=0' in r.stdout,
               r.stdout.split("\n")[2][:70])
            ck(case,"无倒序丢弃",'outOfOrderDropped=0' in r.stdout,r.stdout.split("\n")[2][:70])
            ck(case,"首点参与新片段事件",
               len(a)==1 and a[0]["pairKey"]=="1-2" and near(a[0]["startActualTime"],0.300),rng(a))
            ck(case,"事件区间 0.300~0.700 frames=3",
               bool(a) and near(a[0]["endActualTime"],0.700) and a[0]["frames"]=="3",rng(a))
        elif case=="P103G":
            # 倒序点：actualTime 0.250 <= 旧片段最后一点 0.300，必须拒绝
            ck(case,"倒序点被拒绝",'outOfOrderDropped=1' in r.stdout,r.stdout.split("\n")[2][:70])
            ck(case,"未被当作重复帧",'duplicatesDropped=0' in r.stdout,r.stdout.split("\n")[2][:70])
            ck(case,"只接受 3 点",'rowsAccepted=3' in r.stdout,r.stdout.split("\n")[2][:70])
            ck(case,"无 timeGap 干扰",'breakpoints=0' in r.stdout,r.stdout.split("\n")[2][:70])
            ck(case,"未产出事件",'eventsTotal=0' in r.stdout,r.stdout.split("\n")[3][:60])

for l in lines: print(l)
print(f"\nTOTAL={len(lines)} FAILS={len(fails)}")
sys.exit(1 if fails else 0)
