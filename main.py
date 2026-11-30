import networkx as nx
import asyncio
import math
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

app = FastAPI()
@app.get("/")
async def get_index():
    return FileResponse("visualization.html")

print ("Hello world")
G = nx.Graph()
#wezly
#stacje
G.add_node("StacjaA", x = 0, y = 0, role = "station")
G.add_node("StacjaB", x = 10, y = 10, role = "station")
G.add_node("StacjaC", x = 30, y = 10, role = "station")
#skrzyż
G.add_node("Skrzyżowanie1", x = 10, y = 0, role ="junction")
G.add_node("Skrzyżowanie2", x=0, y = 10, role = "junction")
G.add_node("Skrzyżowanie3", x =20, y = 10, role = "junction")
#ładow
G.add_node("Stacja Ładowania", x = 20, y = 0, role = "chargingStation")

#krawedzie
G.add_edge("StacjaA", "Skrzyżowanie1", weight = 10)
G.add_edge("Skrzyżowanie1", "Stacja Ładowania", weight =10)

G.add_edge("StacjaA", "Skrzyżowanie2", weight = 10)
G.add_edge("Skrzyżowanie1", "StacjaB", weight = 10)
G.add_edge("Stacja Ładowania", "Skrzyżowanie3", weight = 10)

G.add_edge("Skrzyżowanie2", "StacjaB", weight = 10)
G.add_edge("StacjaB", "Skrzyżowanie3", weight = 10)
G.add_edge("Skrzyżowanie3", "StacjaC", weight = 10)

@app.get("/api/graph")
async def getGraph():
    nodes = [
        {
            "id": nodeID,
            "x": attrs["x"],
            "y": attrs["y"],
            "role": attrs.get("role", "junction")
        }
        for nodeID, attrs in G.nodes(data=True)
    ]
    edges = [
        {
            "from": u,
            "to": v,
            "weight": attrs.get("weight", 1)
        }
        for u, v, attrs in G.edges(data=True)
    ]
    return {"nodes": nodes, "edges": edges}

print(G.nodes(data=True))
print(G.edges(data=True))

class AGV:
    def __init__(self, agvID, currentNode, G, status="idle", battery=100):
        self.agvID = agvID
        self.currentNode = currentNode
        self.x = G.nodes[currentNode]['x']
        self.y = G.nodes[currentNode]['y']
        self.status = status
        self.path = []
        self.battery = battery
        self.activeTask = None
        self.currentTarget = None
        self.isVacating = False
    def print_info(self):
        print(f"AGV: {self.agvID} is located in node: {self.currentNode}, coordinates: ({self.x:.1f}, {self.y:.1f}). AGV status: {self.status}. AGV battery: {self.battery})")
class Task:
    def __init__(self, taskID, startNode, targetNode, assignedAGV = "AUTO"):
        self.taskID = taskID
        self.startNode = startNode
        self.targetNode = targetNode
        self.assignedAGV = assignedAGV

def calculateDistance(x,y,targetX, targetY, velocity):
    dx = targetX -x 
    dy = targetY - y
    distance = math.sqrt((targetX - x)**2 + (targetY - y)**2)
    if distance <= velocity:
        return targetX, targetY
    else:
        newX = x + (dx/distance)*velocity
        newY = y + (dy/distance)*velocity
        return newX, newY
    
async def moveAGV(agv, targetNode, velocity, graph, websocket, lockedNodes, activeEdges, fleet = None):
    while agv.currentNode != targetNode:
        #wezly zajete przez inne wozki ponad limit pojemnosci
        blocked = [node for node, owner in lockedNodes.items() if agv.agvID not in owner and len(owner) >= getNodeCapacity(graph, node)]
        availableNodes = [n for n in graph.nodes if n not in blocked or n== agv.currentNode or n== targetNode]
        tempGraph = graph.subgraph(availableNodes)
        try:
            path = nx.shortest_path(tempGraph, agv.currentNode, targetNode, weight='weight')
            nextNode = path[1]
            print(f"AGV: {agv.agvID} is moving from {agv.currentNode} to {targetNode} via path: {path}")
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            print(f"AGV: {agv.agvID} is waiting to move on")
            await asyncio.sleep(0.3)
            continue
        u = agv.currentNode
        v = nextNode

        #oczeikwanie na wolne miejsca w nextNode oraz na brak ruchu w przeciwną stroę
        while True:
            nodeFull = (agv.agvID not in lockedNodes.get(v, []) and len(lockedNodes.get(v,[]))>=getNodeCapacity(graph,v))
            oppositeTraffic = False
            for owner in activeEdges.get((v,u), []):
                if owner != agv.agvID:
                    oppositeTraffic = True
                    break
            if not nodeFull and not oppositeTraffic:
                break
            if nodeFull:
                print(f"AGV: {agv.agvID} is waiting for node: {v}")
                if fleet and graph.nodes[v].get("role") == "station":
                    for other in fleet:
                        if (
                            other.agvID != agv.agvID
                            and other.currentNode == v
                            and other.status == "idle"
                            and not getattr(other, "isVacating", False)
                        ):
                            asyncio.create_task(
                                vacateNode(other, graph, websocket, lockedNodes, activeEdges)
                            )
                            break
            else:
                print(f"AGV: {agv.agvID} is waiting for opposite direction on edge: {u} <-> {v}")
            await asyncio.sleep(0.3)

        nodeOccupants = lockedNodes.setdefault(nextNode, [])
        if agv.agvID not in nodeOccupants:
            nodeOccupants.append(agv.agvID)

        edgeOccupants = activeEdges.setdefault((u, v), [])
        if agv.agvID not in edgeOccupants:
            edgeOccupants.append(agv.agvID)

        targetX = graph.nodes[nextNode]["x"]
        targetY = graph.nodes[nextNode]["y"]

        while(agv.x, agv.y) != (targetX, targetY):
            agv.x, agv.y = calculateDistance(agv.x, agv.y, targetX, targetY, velocity)
            agv.print_info()

            await websocket.send_json({
                "AGV": agv.agvID, 
                "CurrentNode": agv.currentNode, 
                "Coordinates": (agv.x, agv.y),
                "Status": agv.status,
                "Battery": agv.battery
            })
            await asyncio.sleep(0.3)

        #zwolnienie kierunku (u, v) i węzła u
        if (u, v) in activeEdges and agv.agvID in activeEdges[(u, v)]:
            activeEdges[(u, v)].remove(agv.agvID)
            if not activeEdges[(u, v)]:
                activeEdges.pop((u, v), None)

        if u in lockedNodes and agv.agvID in lockedNodes[u]:
            lockedNodes[u].remove(agv.agvID)
            if not lockedNodes[u]:
                lockedNodes.pop(u, None)

        agv.currentNode = v
        print(f"AGV: {agv.agvID} has reached node: {v}")

async def vacateNode(agv, graph, websocket, lockedNodes, activeEdges ={}):
    if getattr(agv, "isVacating", False):
        return
    agv.isVacating = True
    try: 
        for neighbor in graph.neighbors(agv.currentNode):
            if len(lockedNodes.get(neighbor,[]))<getNodeCapacity(graph, neighbor) and (agv.agvID not in lockedNodes.get(neighbor, [])):
                print(f"AGV: {agv.agvID} vacating node {agv.currentNode} -> moving to {neighbor}")
                await moveAGV(agv,neighbor, 2, graph, websocket, lockedNodes, activeEdges)
                return
        print(f"AGV: {agv.agvID} cannot vacate {agv.currentNode} - no free neighbor")
    finally:
        agv.isVacating = False

def getNodeCapacity(graph, nodeID):
    role = graph.nodes[nodeID].get("role", "station")
    if(role == "chargingStation"):
        return 10
    elif(role == "junction"):
        return 2
    else:
        return 1

async def processTask(agv, task, graph, websocket, lockedNodes, fleet, activeEdges):
    agv.status = "busy"
    agv.activeTask = task
    agv.currentTarget = task.startNode if agv.currentNode != task.startNode else task.targetNode
    print(f"Task: {task.taskID} for AGV: {agv.agvID}")

    if agv.currentNode != task.startNode:
        print(f"AGV: {agv.agvID} is moving to start task's node: {task.startNode}")
        await moveAGV(agv, task.startNode, 2, graph, websocket, lockedNodes, activeEdges, fleet)

    agv.currentTarget = task.targetNode
    print(f"AGV: {agv.agvID} transporitng task: {task.taskID} to target: {task.targetNode}")
    await moveAGV(agv, task.targetNode, 2, graph, websocket, lockedNodes, activeEdges, fleet)

    #rozladunek
    await asyncio.sleep(1.0)

    agv.status = "idle"
    await websocket.send_json({
                        "AGV": agv.agvID, 
                        "CurrentNode": agv.currentNode, 
                        "Coordinates": (agv.x, agv.y),
                        "Status": agv.status,
                        "Battery": agv.battery
                    })
    print(f" Task: {task.taskID} completed by AGV: {agv.agvID}")

    #czy inny wozek chce dotrzec do wezla
    needsNode = any(
        other.agvID != agv.agvID
        and other.status == "busy"
        and (
            getattr(other, "currentTarget", None) == agv.currentNode
            or getattr(getattr(other, "activeTask", None), "targetNode", None) == agv.currentNode)
        for other in fleet
    )
    print("DEBUG vacate:", agv.agvID, "node:", agv.currentNode, "role:", graph.nodes[agv.currentNode].get("role"), "needsNode:", needsNode, "locked:", lockedNodes)
    if needsNode and graph.nodes[agv.currentNode].get("role") == "station":
        await vacateNode(agv, graph, websocket, lockedNodes, activeEdges ={})
    agv.currentTarget = None

def getNearestIdleAGV(fleet, startNode, graph):
    idleAGVs = [agv for agv in fleet if agv.status == "idle" and agv.battery >=30]
    if not idleAGVs:
        return None

    return min(
        idleAGVs,
        key = lambda agv: nx.shortest_path_length(graph, agv.currentNode, startNode, weight='weight')
    )

async def chargeAGV(agv, targetNode, graph, websocket, lockedNodes, activeEdges):
    agv.status = "charging"
    agv.isChargingAtStation = False
    await moveAGV(agv, targetNode, 1, graph, websocket, lockedNodes, activeEdges, fleet=None)
    if (targetNode == "Stacja Ładowania" and agv.currentNode == "Stacja Ładowania"):
        agv.isChargingAtStation = True
        while (agv.battery <100):
            await websocket.send_json({
                "AGV": agv.agvID, 
                "CurrentNode": agv.currentNode, 
                "Coordinates": (agv.x, agv.y),
                "Status": agv.status,
                "Battery": agv.battery
            })
            await asyncio.sleep(0.5)
            agv.battery = min(100, round(agv.battery +5, 1))
        agv.isChargingAtStation = False
        agv.status = "idle"
    await websocket.send_json({
        "AGV": agv.agvID, 
        "CurrentNode": agv.currentNode, 
        "Coordinates": (agv.x, agv.y),
        "Status": agv.status,
        "Battery": agv.battery
    })

async def safeSendJson(websocket: WebSocket, payload: dict)->bool:
    try:
        await websocket.send_json(payload)
        return True
    except (WebSocketDisconnect, RuntimeError):
        return False

async def batteryLoop(agv, websocket, graph, lockedNodes, activeEdges):
    while True:
        await asyncio.sleep(1.0)
        if agv.status == "idle" and agv.battery <=30:
            agv.status = "charging"
            sent = await safeSendJson(websocket, {
                "AGV": agv.agvID,
                "CurrentNode": agv.currentNode,
                "Coordinates": (agv.x, agv.y),
                "Status": agv.status,
                "Battery": agv.battery
            })
            if not sent:
                return
            asyncio.create_task(chargeAGV(agv, "Stacja Ładowania", G, websocket, lockedNodes, activeEdges))

        await asyncio.sleep(1.0)

        if not getattr(agv, "isChargingAtStation", False):
            lower = 1
            agv.battery = max(0.0, round(agv.battery - lower, 1))
            sent = await safeSendJson(websocket, {
                            "AGV": agv.agvID,
                            "CurrentNode": agv.currentNode,
                            "Coordinates": (agv.x, agv.y),
                            "Status": agv.status,
                            "Battery": agv.battery
            })
            if not sent:
                return

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    await websocket.send_json({"Status": "Start AGV simulation"})

    fleet = [
            AGV("AGV_1", "StacjaA", G, battery = 20),
            AGV("AGV_2", "StacjaB", G, battery=100),
            AGV("AGV_3", "StacjaC", G, battery = 100)
        ]
    
    lockedNodes = {}
    activeEdges = {}
    bgTasks = []
    for agv in fleet:
        bgTasks.append(asyncio.create_task(batteryLoop(agv, websocket, G, lockedNodes, activeEdges)))
    print(lockedNodes)

    for agv in fleet:
        await websocket.send_json({
            "AGV": agv.agvID,
            "CurrentNode": agv.currentNode,
            "Coordinates": (agv.x, agv.y),
            "Status": agv.status
        })

    taskQueue = [
        Task("Task_1", "StacjaA", "StacjaB"),
        Task("Task_2", "StacjaC", "StacjaB"),
    ]

    for agv in fleet:
        asyncio.create_task(batteryLoop(agv, websocket, G, lockedNodes, activeEdges))
        #następuje nadpisywanie agv do węzłą, mam dwa agv w stacji A i jest nadpisywanie

    try:
        taskID_counter = len(taskQueue) + 1
        while True:
            for task in list(taskQueue):
                agv = None
                if task.assignedAGV == "AUTO":
                    agv = getNearestIdleAGV(fleet, task.startNode, G)
                else:
                    for a in fleet:
                        if a.agvID == task.assignedAGV and a.status == "idle" and a.battery >= 30:
                            agv = a
                            break
                if agv is not None:
                    taskQueue.remove(task)
                    agv.status = "busy"
                    bgTasks.append(asyncio.create_task(processTask(agv, task, G, websocket, lockedNodes, fleet, activeEdges)))

            try:
                data = await asyncio.wait_for(websocket.receive_json(), timeout=0.3)
                if data.get("action") == "add_task":
                    print(f"Odebrano zadanie: ",data)
                    new_task = Task(
                        f"Task_{taskID_counter}", 
                        data["startNode"], 
                        data["targetNode"], 
                        data.get("agv", "AUTO")
                    )
                    taskQueue.append(new_task)
                    taskID_counter += 1
                    await websocket.send_json({"Status": f"New task {new_task.taskID} added to the queue"})
            except asyncio.TimeoutError:
                pass
    except (WebSocketDisconnect, asyncio.CancelledError):
        print("WebSocket connection closed")
    finally:
        for t in bgTasks:
            if not t.done():
                t.cancel()
        if bgTasks:
            await asyncio.gather(*bgTasks, return_exceptions=True)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)

 