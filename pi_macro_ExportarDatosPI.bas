Option Explicit

' ============================================================
' Exporta las últimas 12 h de los tags de PI (chancador primario + todos los
' gráficos del display, ej. harneros) y las sube al servidor.
' Versión optimizada:
'   1. Arma el texto con un arreglo + Join (antes: concatenación, muy lenta con miles de puntos)
'   2. Sube 12 archivos por envío y 3 envíos a la vez (antes: un archivo por envío, ~1 s cada uno)
'   3. No vuelve a subir un tag que no cambió (ej. RUN, LAL016, DPI023/025),
'      salvo cada 10 min para que el servidor sepa que sigue llegando
'   4. Timeouts en la conexión (antes podía quedar colgado si Render estaba dormido)
'   5. La espera de 60 s ya no usa 100% de CPU
'   6. Ventana fija de 12 h, sin depender del rango del Trend1
'   7. SUBIDA INCREMENTAL: después de la primera vez, cada tag manda solo lo nuevo
'      desde su último envío (con 10 min de solape). El servidor lo une con lo que ya
'      tiene. Cada tag manda sus 12 h completas una vez por hora como respaldo
'      (repartidas en la hora para que no coincidan todos en el mismo ciclo).
'   8. Lee los gráficos de todos los displays abiertos (Chancado + Ripios) con una sola macro
' ============================================================

Private Const URL_SERVIDOR As String = "https://datos-primario.onrender.com/api/upload"
Private Const VENTANA_INICIO As String = "*-12h"   ' el servidor guarda solo las últimas 12 h
Private Const VENTANA_FIN As String = "*"
Private Const SEGUNDOS_CICLO As Long = 60
Private Const MAX_PARALELO As Long = 3              ' envíos simultáneos
Private Const ARCHIVOS_POR_ENVIO As Long = 12       ' archivos (tags) por envío
Private Const MAX_INTENTOS As Long = 3
Private Const REENVIO_SIN_CAMBIOS_MIN As Long = 10  ' reenviar igual cada 10 min (detector "sin datos" avisa a los 30)
Private Const SOLAPE_MIN As Long = 10                ' minutos que se repiten en cada envío incremental
Private Const COMPLETO_CADA_MIN As Long = 60         ' cada cuánto se mandan las 12 h completas de un tag

#If VBA7 Then
    Private Declare PtrSafe Sub Sleep Lib "kernel32" (ByVal dwMilliseconds As Long)
#Else
    Private Declare Sub Sleep Lib "kernel32" (ByVal dwMilliseconds As Long)
#End If

Public bDetenerBucle As Boolean
Public bModoContinuo As Boolean

' Último dato y hora de subida por tag, para no reenviar lo que no cambió
Private ultimoDato As Object     ' Scripting.Dictionary: tag -> "fecha|valor|n" del último punto
Private ultimaSubida As Object   ' Scripting.Dictionary: tag -> Date
Private ultimoTs As Object       ' Scripting.Dictionary: tag -> hora PI del último punto enviado
Private ultimoCompleto As Object ' Scripting.Dictionary: tag -> Date del último envío de 12 h
Private listaTags As Variant     ' tags a exportar (se arma una vez)

' Tags fijos del chancador primario (se suben aunque no estén en un gráfico)
Private Function TagsFijos() As Variant
    TagsFijos = Array( _
        "S110CR001:II", "S110CR01:TIT028A", "S110CR01:PIT017", "S110CR01:ZIT011", _
        "S110CR01:VIT014A", "S110CR01:VIT014B", "S110CR01:LIT029", "C120STOCKPILE:LIT", _
        "S110CR01:TIT019", "S110CR01:TIT020", "S110CR01:TIT028B", "S110CR01:TIT015A", _
        "S110CR01:TIT015B", "S110CR01:PIT019", "S110CR01:PIT020", "S110CR001:DPI025", _
        "S110CR001:DPI026", "S110CR001:DPI023", "S110CR001:DPI024", "S110CR001041:RUN", _
        "S110CR001041:RUN_BBA", "S110CR001:LAL016", "S110CR01:FIT020", "S110CR01:FIT019", _
        "S120FE001:SIT040")
End Function

' Lista completa: tags fijos + todos los tags de todos los gráficos (Trend) de TODOS los
' displays abiertos en ProcessBook (ej. Chancado y Ripios), incluidos los gráficos dentro de
' grupos. Para agregar equipos basta con abrir su display: no hay que escribir cada sensor.
' Se arma una sola vez y se reutiliza en cada ciclo; si abres otro display o cambias un
' gráfico, ejecuta RecargarTags.
Private Function ObtenerListaTags() As Variant
    Dim d As Object, t As Variant, disp As Object, sym As Object, nDisp As Long
    If Not IsEmpty(listaTags) Then ObtenerListaTags = listaTags: Exit Function

    Set d = CreateObject("Scripting.Dictionary")
    d.CompareMode = 1   ' sin distinguir mayúsculas
    For Each t In TagsFijos()
        If Not d.Exists(CStr(t)) Then d.Add CStr(t), True
    Next t

    On Error Resume Next
    For Each disp In Application.Displays
        nDisp = nDisp + 1
        For Each sym In disp.Symbols
            AgregarTagsSimbolo sym, d
        Next sym
    Next disp
    On Error GoTo 0
    ' Si no se pudo recorrer Application.Displays, al menos el display de esta macro
    If nDisp = 0 Then
        For Each sym In ThisDisplay.Symbols
            AgregarTagsSimbolo sym, d
        Next sym
    End If

    listaTags = d.Keys
    Debug.Print "Displays: " & nDisp & " · tags a exportar (" & d.Count & "): " & Join(d.Keys, ", ")
    ObtenerListaTags = listaTags
End Function

' Gráfico: agrega sus trazas. Grupo: entra a los símbolos que contiene.
Private Sub AgregarTagsSimbolo(sym As Object, d As Object)
    Dim n As Long, k As Long, nombre As String, hijos As Object, hijo As Object
    On Error Resume Next
    ' Solo los gráficos tienen trazas: en cualquier otro símbolo TraceCount da error y n queda en 0
    n = 0
    n = sym.TraceCount
    For k = 1 To n
        nombre = ""
        nombre = LimpiarTag(sym.GetTagName(k))
        If Len(nombre) > 0 Then
            If Not d.Exists(nombre) Then d.Add nombre, True
        End If
    Next k
    Set hijos = Nothing
    Set hijos = sym.GroupedSymbols
    If Not hijos Is Nothing Then
        For Each hijo In hijos
            AgregarTagsSimbolo hijo, d
        Next hijo
    End If
End Sub

' "\\SERVIDOR\S145SN005:TIT150A" -> "S145SN005:TIT150A"
Private Function LimpiarTag(ByVal s As String) As String
    Dim p As Long
    s = Trim$(s)
    p = InStrRev(s, "\")
    If p > 0 Then s = Mid$(s, p + 1)
    LimpiarTag = s
End Function

Public Sub RecargarTags()
    listaTags = Empty
    ObtenerListaTags
End Sub

' ------------------------------------------------------------
' Bucle continuo: un ciclo por minuto hasta que bDetenerBucle = True
' ------------------------------------------------------------
Public Sub ExportarDatosPI_Continuo()
    Dim inicio As Date
    bDetenerBucle = False
    bModoContinuo = True

    Do While Not bDetenerBucle
        inicio = Now
        On Error Resume Next
        ExportarDatosPI
        On Error GoTo 0

        ' Espera hasta completar el minuto sin consumir CPU, revisando el botón de detener
        Do While DateDiff("s", inicio, Now) < SEGUNDOS_CICLO And Not bDetenerBucle
            Sleep 250
            DoEvents
        Loop
    Loop

    bModoContinuo = False
    Debug.Print "Bucle detenido por el usuario."
    MsgBox "Bucle detenido por el usuario.", vbInformation, "PI ProcessBook"
End Sub

Public Sub DetenerExportacion()
    bDetenerBucle = True
End Sub

' ------------------------------------------------------------
' Un ciclo: lee todos los tags y sube los que cambiaron
' ------------------------------------------------------------
Public Sub ExportarDatosPI()
    On Error GoTo ControlError

    Dim srv As PISDK.Server
    Dim tags As Variant, i As Long
    Dim nombres() As String, contenidos() As String, claves() As String
    Dim n As Long, omitidos As Long, ok As Boolean
    Dim t0 As Double, contenido As String, clave As String, nombre As String
    Dim tag As String, completo As Boolean, tsFin As Date, nCompletos As Long

    t0 = Timer
    If ultimoDato Is Nothing Then
        Set ultimoDato = CreateObject("Scripting.Dictionary")
        Set ultimaSubida = CreateObject("Scripting.Dictionary")
        Set ultimoTs = CreateObject("Scripting.Dictionary")
        Set ultimoCompleto = CreateObject("Scripting.Dictionary")
    End If

    Set srv = PISDK.Servers.DefaultServer
    tags = ObtenerListaTags()
    ReDim nombres(0 To UBound(tags)): ReDim contenidos(0 To UBound(tags)): ReDim claves(0 To UBound(tags))

    For i = LBound(tags) To UBound(tags)
        tag = CStr(tags(i))
        ' 12 h completas la primera vez y luego una vez por hora; el resto, solo lo nuevo
        completo = True
        If ultimoTs.Exists(tag) And ultimoCompleto.Exists(tag) Then
            completo = DateDiff("n", ultimoCompleto(tag), Now) >= COMPLETO_CADA_MIN
        End If
        If completo Then
            ok = ArmarArchivo(srv, tag, VENTANA_INICIO, contenido, clave, tsFin)
        Else
            ok = ArmarArchivo(srv, tag, DateAdd("n", -SOLAPE_MIN, ultimoTs(tag)), contenido, clave, tsFin)
        End If
        If ok Then
            If DebeSubir(tag, clave) Then
                ' Sin datos nuevos pero toca el aviso de los 10 min: se manda el tag completo
                ' (un tag que no cambia tiene pocos puntos, así que pesa poco)
                If Not completo And ultimoDato.Exists(tag) Then
                    If ultimoDato(tag) = clave Then
                        completo = True
                        ok = ArmarArchivo(srv, tag, VENTANA_INICIO, contenido, clave, tsFin)
                    End If
                End If
                If ok Then
                    nombre = NombreArchivo(tag)
                    nombres(n) = nombre: contenidos(n) = contenido
                    claves(n) = tag & vbTab & clave & vbTab & CStr(CDbl(tsFin)) & vbTab & IIf(completo, "1", "0")
                    If completo Then nCompletos = nCompletos + 1
                    n = n + 1
                End If
            Else
                omitidos = omitidos + 1
            End If
        End If
        DoEvents
    Next i

    If n > 0 Then SubirEnParalelo nombres, contenidos, claves, n

    Debug.Print Format(Now, "dd-mm-yyyy hh:nn:ss") & "  ciclo: " & n & " subidos (" & nCompletos & " completos), " & _
                omitidos & " sin cambios, " & Format(Timer - t0, "0.0") & " s"
    Exit Sub

ControlError:
    Debug.Print "ERROR en la descarga: " & Err.Number & " - " & Err.Description
    If Not bModoContinuo Then
        MsgBox "Error en la descarga de datos." & vbCrLf & "Código: " & Err.Number & vbCrLf & _
               "Detalle: " & Err.Description, vbCritical, "PI ProcessBook"
    End If
End Sub

' Lee los valores del tag y arma el TXT en formato PI. Devuelve False si el tag no existe.
' inicio: "*-12h" (completo) o la hora (Date) desde donde leer (incremental).
' tsFin: hora del último punto leído.
Private Function ArmarArchivo(srv As PISDK.Server, tag As String, ByVal inicio As Variant, ByRef contenido As String, _
                              ByRef clave As String, ByRef tsFin As Date) As Boolean
    Dim pt As PISDK.PIPoint, vals As PISDK.PIValues, v As PISDK.PIValue
    Dim lineas() As String, total As Long, i As Long

    tsFin = 0
    On Error Resume Next
    Set pt = srv.PIPoints(tag)
    If Err.Number <> 0 Then
        Debug.Print "Tag no encontrado: " & tag
        Exit Function
    End If
    On Error GoTo 0

    Set vals = pt.Data.RecordedValues(inicio, VENTANA_FIN, btInside)
    total = vals.Count

    ReDim lineas(0 To total + 3)
    lineas(0) = "Name" & vbTab & tag
    lineas(1) = "Data Type" & vbTab & "Float32"
    lineas(2) = "Number of Values" & vbTab & total
    lineas(3) = "Time" & vbTab & "Value" & vbTab & "Value Attributes"
    For i = 1 To total
        Set v = vals(i)
        lineas(i + 3) = Format$(v.TimeStamp.LocalDate, "dd-mm-yyyy H:nn:ss") & vbTab & TextoValor(v.Value) & vbTab & "0"
    Next i

    contenido = Join(lineas, vbCrLf) & vbCrLf
    ' Clave para saber si cambió: el último punto (hora y valor)
    If total > 0 Then
        clave = Replace(lineas(total + 3), vbTab, " ")   ' sin tabs: claves() usa tab como separador
        tsFin = vals(total).TimeStamp.LocalDate
    Else
        clave = "0"
    End If
    ArmarArchivo = True
End Function

' Número con coma decimal; estados digitales (Bad Input, DETENIDO, etc.) por su nombre
Private Function TextoValor(valor As Variant) As String
    If IsObject(valor) Then
        TextoValor = valor.Name
    Else
        TextoValor = Replace(CStr(valor), ".", ",")
    End If
End Function

Private Function NombreArchivo(tag As String) As String
    Dim s As String, c As Variant
    s = tag
    For Each c In Array(":", "/", "\", "*", "?", """", "<", ">", "|")
        s = Replace(s, c, "_")
    Next c
    NombreArchivo = s & "_" & Format$(Now, "ddmmyyyy_hhnnss") & ".txt"
End Function

Private Function DebeSubir(tag As String, clave As String) As Boolean
    If Not ultimoDato.Exists(tag) Then DebeSubir = True: Exit Function
    If ultimoDato(tag) <> clave Then DebeSubir = True: Exit Function
    DebeSubir = DateDiff("n", ultimaSubida(tag), Now) >= REENVIO_SIN_CAMBIOS_MIN
End Function

' ------------------------------------------------------------
' Sube los archivos agrupados (ARCHIVOS_POR_ENVIO por envío) y hasta MAX_PARALELO envíos
' a la vez. Reintenta los envíos que fallan.
' ------------------------------------------------------------
Private Sub SubirEnParalelo(nombres() As String, contenidos() As String, claves() As String, n As Long)
    Dim pendientes As Collection, fallidos As Collection, intento As Long
    Dim lote As Variant, desde As Long, k As Long, j As Long, indices() As Long
    Dim http() As Object, enCurso() As Variant, estado As Long, partes() As String, idx As Variant

    Randomize
    ' Arma los lotes: cada uno es un arreglo con los índices de sus archivos
    Set pendientes = New Collection
    For desde = 0 To n - 1 Step ARCHIVOS_POR_ENVIO
        ReDim indices(0 To Application_Min(ARCHIVOS_POR_ENVIO, n - desde) - 1)
        For k = 0 To UBound(indices): indices(k) = desde + k: Next k
        pendientes.Add indices
    Next desde

    For intento = 1 To MAX_INTENTOS
        Set fallidos = New Collection
        Do While pendientes.Count > 0
            j = 0
            ReDim http(0 To MAX_PARALELO - 1): ReDim enCurso(0 To MAX_PARALELO - 1)
            Do While pendientes.Count > 0 And j < MAX_PARALELO
                enCurso(j) = pendientes(1): pendientes.Remove 1
                Set http(j) = IniciarSubida(enCurso(j), nombres, contenidos)
                j = j + 1
            Loop
            For k = 0 To j - 1
                estado = EsperarRespuesta(http(k))
                If estado = 200 Then
                    For Each idx In enCurso(k)
                        partes = Split(claves(idx), vbTab)
                        ultimoDato(partes(0)) = partes(1)
                        ultimaSubida(partes(0)) = Now
                        If CDbl(partes(2)) > 0 Then ultimoTs(partes(0)) = CDate(CDbl(partes(2)))
                        If partes(3) = "1" Then
                            If ultimoCompleto.Exists(partes(0)) Then
                                ultimoCompleto(partes(0)) = Now
                            Else
                                ' Primera vez: se reparte el próximo envío completo dentro de la hora
                                ultimoCompleto(partes(0)) = DateAdd("n", -Int(Rnd * COMPLETO_CADA_MIN), Now)
                            End If
                        End If
                    Next idx
                Else
                    Debug.Print "Intento " & intento & " fallido (HTTP " & estado & ") en un envío de " & _
                                (UBound(enCurso(k)) + 1) & " archivos"
                    fallidos.Add enCurso(k)
                End If
            Next k
        Loop
        If fallidos.Count = 0 Then Exit Sub
        Set pendientes = fallidos
        If intento < MAX_INTENTOS Then Sleep 3000
    Next intento

    For Each lote In pendientes
        For Each idx In lote
            Debug.Print "ERROR FINAL al subir " & nombres(idx)
        Next idx
    Next lote
End Sub

Private Function Application_Min(a As Long, b As Long) As Long
    If a < b Then Application_Min = a Else Application_Min = b
End Function

' Un envío con varios archivos (campo "files" del formulario)
Private Function IniciarSubida(indices As Variant, nombres() As String, contenidos() As String) As Object
    Dim http As Object, boundary As String, partes() As String, k As Long, idx As Variant
    boundary = "----PIBoundary" & Format(Now, "yyyymmddhhnnss") & Int(Rnd * 1000000)
    ReDim partes(0 To UBound(indices) + 1)
    k = 0
    For Each idx In indices
        partes(k) = "--" & boundary & vbCrLf & _
                    "Content-Disposition: form-data; name=""files""; filename=""" & nombres(idx) & """" & vbCrLf & _
                    "Content-Type: text/plain" & vbCrLf & vbCrLf & _
                    contenidos(idx) & vbCrLf
        k = k + 1
    Next idx
    partes(k) = "--" & boundary & "--" & vbCrLf

    On Error Resume Next
    Set http = CreateObject("MSXML2.ServerXMLHTTP.6.0")
    If http Is Nothing Then Set http = CreateObject("MSXML2.ServerXMLHTTP")
    ' resolver, conectar, enviar, recibir (ms). Recibir largo por si Render está "despertando"
    http.setTimeouts 10000, 30000, 60000, 120000
    http.Open "POST", URL_SERVIDOR, True      ' True = asíncrono, para varios envíos a la vez
    http.setRequestHeader "Content-Type", "multipart/form-data; boundary=" & boundary
    http.send Join(partes, "")
    Set IniciarSubida = http
End Function

' Devuelve el código HTTP (0 si hubo error de conexión o timeout)
Private Function EsperarRespuesta(http As Object) As Long
    On Error Resume Next
    Dim t As Date
    If http Is Nothing Then Exit Function
    t = Now
    Do While http.readyState <> 4 And DateDiff("s", t, Now) < 120
        http.waitForResponse 1      ' espera hasta 1 s sin usar CPU
        DoEvents
    Loop
    If http.readyState = 4 Then EsperarRespuesta = http.Status Else http.abort
End Function
