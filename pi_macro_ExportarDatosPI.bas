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
Private Const ARCHIVOS_POR_ENVIO As Long = 36       ' archivos (tags) por envío (antes 12: el servidor los atiende de a uno)
Private Const MAX_BYTES_ENVIO As Long = 1500000     ' y no más de ~1,5 MB por envío (las 12 h completas pesan mucho)
Private Const BLOQUE_SUBIDA As Long = 108           ' se sube cada 108 tags leídos, sin esperar a leer todos
Private Const MAX_INTENTOS As Long = 3
Private Const REENVIO_SIN_CAMBIOS_MIN As Long = 10  ' reenviar igual cada 10 min (detector "sin datos" avisa a los 30)
Private Const SOLAPE_MIN As Long = 10                ' minutos que se repiten en cada envío incremental
' False: se suben solo las listas fijas (TagsFijos, TagsPlanta, TagsNaveEW) y se pueden borrar
' los gráficos de la pantalla de exportación. True: además se suman los gráficos de los displays abiertos.
Private Const LEER_DISPLAYS As Boolean = False
Private Const COMPLETO_CADA_MIN As Long = 180        ' cada cuánto se mandan las 12 h completas de un tag (respaldo; antes 60)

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
Private servidorDe As Object      ' Scripting.Dictionary: tag -> servidor PI donde está
Private noEncontrado As Object    ' Scripting.Dictionary: tag -> Date del último intento fallido
Private listaTags As Variant     ' tags a exportar (se arma una vez)
Private cadaCiclos As Object      ' Scripting.Dictionary: tag -> se lee cada 1, 2 o 3 ciclos
Private nCiclo As Long            ' contador de ciclos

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

' Todos los tags de Chancado, Tambores y Ripios que se subían desde los gráficos de los displays
' (lo que llegó a la web en las últimas 24 h al 10-12-2026, 851 tags). Con esta lista ya no hace
' falta tener displays con gráficos abiertos. Para agregar un tag, súmalo aquí o en TagsFijos.
Private Function TagsPlanta1() As Variant
    Dim s As String
    s = s & "140_CH2_L1:CR00201_AI,140_CH2_L2:CR00301_AI,140_CH2_L3:CR00401_AI,140CR002:PSL017A,140CR003:PSL067A,145_CH3_L1:CR00601_AI,145_CH3_L1:CR00701_AI,145_CH3_L2:CR00801_AI,"
    s = s & "145_CH3_L2:CR00901_AI,145_CH3_L3:CR01001_AI,145_CH3_L3:CR01101_AI,145CR006:PSL167A,145CR007:PSL217A,145CR008:PSL267A,145CR009:PSL317A,220RC01_220WE2510_01_01,"
    s = s & "220RC01_220WE2510_01_02,A130CV002:LHWIT,A140CR002:EMPTY,A140CR003:EMPTY,A140CR004:EMPTY,A145CR006:EMPTY,A145CR007:EMPTY,A145CR008:EMPTY,"
    s = s & "A145CR009:EMPTY,A145CR010:EMPTY,A145CR011:EMPTY,A145CV012:EMPTY,A147CV013:LHWIT,A147CV014:LHWIT,A147CV015:LHWIT,A160CV020:EMPTY,"
    s = s & "A160CV021:EMPTY,C120STOCKPILE:LIT,C130CV002:RUN,C130CV002:WIT076,C140CH_SEC:L123_WIT,C145CV010:WIT480,C145FINO_TER:%,C145FINO:%,"
    s = s & "C147AGLOM_L1:HRS_TUR_ACT,C147AGLOM_L1:HRS_TUR_ANT,C147AGLOM_L1:REND_TUR_ACT,C147AGLOM_L1:REND_TUR_ANT,C147AGLOM_L2:HRS_TUR_ACT,C147AGLOM_L2:HRS_TUR_ANT,C147AGLOM_L2:REND_TUR_ACT,C147AGLOM_L2:REND_TUR_ANT,"
    s = s & "C147AGLOM_L3:HRS_TUR_ACT,C147AGLOM_L3:HRS_TUR_ANT,C147AGLOM_L3:REND_TUR_ACT,C147AGLOM_L3:REND_TUR_ANT,C147CV013:TON_TURN_ACT,C147CV013:TON_TURN_ANT,C147CV013:WIT217,C147CV014:TON_TURN_ACT,"
    s = s & "C147CV014:TON_TURN_ANT,C147CV014:WIT267,C147CV015:TON_TURN_ACT,C147CV015:TON_TURN_ANT,C147CV015:WIT317,C150AD001:ACID_M3_TURN_ACT,C150AD001:ACID_M3_TURN_ANT,C150AD001:AGUA_M3_TURN_ACT,"
    s = s & "C150AD001:AGUA_M3_TURN_ANT,C150AD001:FIC002,C150AD001:FIC004,C150AD001:TCURADO_ACT,C150AD001:TCURADO_ANT,C150AD002:ACID_M3_TURN_ACT,C150AD002:ACID_M3_TURN_ANT,C150AD002:AGUA_M3_TURN_ACT,"
    s = s & "C150AD002:AGUA_M3_TURN_ANT,C150AD002:FIC052,C150AD002:FIC054,C150AD002:TCURADO_ACT,C150AD002:TCURADO_ANT,C150AD003:ACID_TURN_ACT,C150AD003:ACID_TURN_ANT,C150AD003:AGUA_TURN_ACT,"
    s = s & "C150AD003:AGUA_TURN_ANT,C150AD003:FIC102,C150AD003:FIC104,C150AD003:TCURADO_ACT,C150AD003:TCURADO_ANT,C150APIL:WIT,RC05_220NE2508_01,RC05_220NE2508_02,"
    s = s & "RC05_220NE2508_03,RC05_220NE2508_04,RC05_220NE2511_01,RC05_220NE2511_02,RC05_220NE2511_03,RC05_220NE2511_04,RC05_220NE2511_05,RC05_220NE2511_06,"
    s = s & "RC05_220TE2501_07,RC05_220TE2501_08,RC05_220TE2502_01,RC05_220TE2502_02,RC05_220TE2502_03,RC05_220TE2502_04,RC05_220TE2502_05,RC05_220TE2502_06,"
    s = s & "RC05_220TE2502_07,RC05_220TE2502_08,RC05_220TE2502_09,RC05_220TE2502_10,RC05_220TE2502_11,RC05_220TE2502_12,RC05_220TE2502_13,RC05_220TE2502_14,"
    s = s & "RC05_220TE2502_15,RC05_220TE2502_16,RC05_220TE2511_03,RC05_220TE2511_04,RC05_220TE2511_05,RC05_220TE2511_06,RC05_220TE2519_02,RC05_220TE2561_01,"
    s = s & "RC05_220WE2510_01_03,RC05_220ZE2527_01,RC05_220ZE2527_02,RC05_220ZE2528_01,RC05_220ZE2528_02,S110CR001:DPI023,S110CR001:DPI024,S110CR001:DPI025,"
    s = s & "S110CR001:DPI026,S110CR001:II,S110CR001:LAL016,S110CR001041:RUN,S110CR001041:RUN_BBA,S110CR01:CR001_T1,S110CR01:CR001_T2,S110CR01:CR001_T3,"
    s = s & "S110CR01:CR001_T4,S110CR01:CR001_T5,S110CR01:CR001_T6,S110CR01:CR001_T7,S110CR01:CR001_T8,S110CR01:FIT019,S110CR01:FIT020,S110CR01:LIT029,"
    s = s & "S110CR01:PIT017,S110CR01:PIT019,S110CR01:PIT020,S110CR01:TIT015A,S110CR01:TIT015B,S110CR01:TIT019,S110CR01:TIT020,S110CR01:TIT028A,"
    s = s & "S110CR01:TIT028B,S110CR01:VIT014A,S110CR01:VIT014B,S110CR01:ZIT011,S120CR002:VENT1,S120CR002:VENT2,S120CR003:VENT1,S120CR003:VENT2,"
    s = s & "S120CV001:II,S120CV001:SIT010,S120CV001:TITM01,S120CV001:TITM02,S120CV001:TITM03,S120CV001:WIT014,S120CV001002:II,S120CV001003:II,"
    s = s & "S120FE001:SIT040,S130:FE007011_ST,S130CV002:CV002_ST,S130CV002:II,S130CV002:SIT071,S130CV003:WIT026,S130FE002:SIT081,S130FE003:SIT091,"
    s = s & "S130FE004:SIT001,S130FE004011:FE004011_AI,S130FE005:SIT011,S130FE005011:FE005011_AI,S140:CR004_AI,S140:CR00403_RUN,S140:CV008_II,S140:PDIT113,"
    s = s & "S140:SN003_AI,S140:TIT107,S140:TIT108,S140:TIT109,S140CR002:AI,S140CR002:PDIT013,S140CR002:PIT010,S140CR002:T1,"
    s = s & "S140CR002:T2,S140CR002:T3,S140CR002:T4,S140CR002:T5,S140CR002:T6,S140CR002:T7,S140CR002:T8,S140CR002:TIT009,"
    s = s & "S140CR002:TIT011,S140CR002:TIT012,S140CR002:TIT015,S140CR002:TT007,S140CR002:TT008,S140CR002:VIT005A,S140CR002:VIT005B,S140CR002:VIT005C,"
    s = s & "S140CR002:VIT005D,S140CR002:ZI016,S140CR002021:II,S140CR002021:RUN,S140CR002022:II,S140CR002022:RUN,S140CR003:AI,S140CR003:LIT052,"
    s = s & "S140CR003:PDIT063,S140CR003:PIT060,S140CR003:SIT003,S140CR003:T1,S140CR003:T2,S140CR003:T3,S140CR003:T4,S140CR003:T5,"
    s = s & "S140CR003:T6,S140CR003:T7,S140CR003:T8,S140CR003:TIT057,S140CR003:TIT058,S140CR003:TIT059,S140CR003:TIT061,S140CR003:TIT062,"
    s = s & "S140CR003:TIT065,S140CR003:VIT055A,S140CR003:VIT055B,S140CR003:VIT055C,S140CR003:VIT055D,S140CR003:ZI066,S140CR003021:II,S140CR003021:RUN,"
    s = s & "S140CR003022:II,S140CR003022:RUN,S140CR004:PIT110,S140CR004:T2,S140CR004:T3,S140CR004:T4,S140CR004:T5,S140CR004:T6,"
    s = s & "S140CR004:T7,S140CR004:T8,S140CR004:TIT111,S140CR004:TIT112,S140CR004:VIT105A,S140CR004:VIT105B,S140CR004:VIT105C,S140CR004:VIT105D,"
    s = s & "S140CR004:ZI116,S140CR004021:II,S140CR004021:RUN,S140CR004022:II,S140CR004022:RUN,S140CR010:PIT360,S140CR010:VIT355A,S140CR010:VIT355B,"
    s = s & "S140CR010:VIT355C,S140CR010:VIT355D,S140CR011:PIT410,S140CR011:VIT405A,S140CR011:VIT405B,S140CR011:VIT405C,S140CR011:VIT405D,S140CV004:WIT126,"
    s = s & "S140CV007:II,S140CV007:SIT095,S140CV008:SIT145,S140FE006:SIT101,S140FE007:SIT111,S140GB002:RUN,S140GB003:RUN,S140GB004:RUN,"
    s = s & "S140SN001:II,S140SN001:LIT001,S140SN001:TIT035A,S140SN001:TIT035B,S140SN001:TIT035C,S140SN001:TIT035D,S140SN001:TIT035E,S140SN001:TIT035F,"
    s = s & "S140SN001:TIT035G,S140SN001:VIT035A,S140SN001:VIT035B,S140SN001:VIT035C,S140SN001:VIT035D,S140SN001:VIT035E,S140SN001:VIT035F,S140SN001:VIT035G,"
    s = s & "S140SN002:II,S140SN002:LIT002,S140SN002:TIT085A,S140SN002:TIT085B,S140SN002:TIT085C,S140SN002:TIT085D,S140SN002:TIT085E,S140SN002:TIT085F,"
    s = s & "S140SN002:TIT085G,S140SN002:VIT085A,S140SN002:VIT085B,S140SN002:VIT085C,S140SN002:VIT085D,S140SN002:VIT085E,S140SN002:VIT085F,S140SN002:VIT085G,"
    s = s & "S140SN003:LIT003,S140SN003:TIT135A,S140SN003:TIT135B,S140SN003:TIT135C,S140SN003:TIT135D,S140SN003:TIT135E,S140SN003:TIT135F,S140SN003:TIT135G,"
    s = s & "S140SN003:VIT135A,S140SN003:VIT135B,S140SN003:VIT135C,S140SN003:VIT135D,S140SN003:VIT135E,S140SN003:VIT135F,S140SN003:VIT135G,S145_SN0010:LIT211,"
    s = s & "S145_SN005:LIT206,S145_SN006:LIT207,S145_SN007:LIT208,S145_SN008:LIT209,S145_SN009:LIT210,S145:CR010_AI,S145:CR01003_RUN,S145:CR01004_RUN,"
    s = s & "S145:CR011_AI,S145:CR01103_RUN,S145:CR01104_RUN,S145:PDIT363,S145:PDIT413,S145:SN009_AI,S145:SN010_AI,s145:WI_FE013,"
    s = s & "S145CR006:AI,S145CR006:PDIT163,S145CR006:PIT160,S145CR006:SIT006,S145CR006:TIT157,S145CR006:TIT158,S145CR006:TIT159,S145CR006:TIT161,"
    s = s & "S145CR006:TIT162,S145CR006:TIT165,S145CR006:VENT1,S145CR006:VENT2,S145CR006:VIT155A,S145CR006:VIT155B,S145CR006:VIT155C,S145CR006:VIT155D,"
    s = s & "S145CR006:ZI166,S145CR006021:II,S145CR006021:RUN,S145CR006022:II,S145CR006022:RUN,S145CR007:AI,S145CR007:PDIT213,S145CR007:PIT210,"
    s = s & "S145CR007:TIT207,S145CR007:TIT208,S145CR007:TIT209,S145CR007:TIT211,S145CR007:TIT212,S145CR007:TIT215,S145CR007:VENT1,S145CR007:VENT2,"
    s = s & "S145CR007:VIT205A,S145CR007:VIT205B,S145CR007:VIT205C,S145CR007:VIT205D,S145CR007:ZI266,S145CR007021:II,S145CR007021:RUN,S145CR007022:II,"
    s = s & "S145CR007022:RUN,S145CR008:AI,S145CR008:PDIT263,S145CR008:PIT260,S145CR008:TIT257,S145CR008:TIT258,S145CR008:TIT259,S145CR008:TIT261,"
    s = s & "S145CR008:TIT262,S145CR008:TIT265,S145CR008:VENT1,S145CR008:VENT2,S145CR008:VIT255A,S145CR008:VIT255B,S145CR008:VIT255C,S145CR008:VIT255D,"
    s = s & "S145CR008:ZI266,S145CR008021:II,S145CR008021:RUN,S145CR008022:II,S145CR008022:RUN,S145CR009:AI,S145CR009:PDIT313,S145CR009:PIT310_R,"
    s = s & "S145CR009:TIT307,S145CR009:TIT308,S145CR009:TIT309,S145CR009:TIT311,S145CR009:TIT312,S145CR009:TIT315,S145CR009:VENT1,S145CR009:VENT2,"
    s = s & "S145CR009:VIT305A,S145CR009:VIT305B,S145CR009:VIT305C,S145CR009:VIT305D,S145CR009:ZI316,S145CR009021:II,S145CR009021:RUN,S145CR009022:II,"
    s = s & "S145CR009022:RUN,"
    TagsPlanta1 = Split(Left$(s, Len(s) - 1), ",")
End Function

Private Function TagsPlanta2() As Variant
    Dim s As String
    s = s & "S145CR010:TIT357,S145CR010:TIT358,S145CR010:TIT359,S145CR010:TIT361,S145CR010:TIT362,S145CR010:TIT365,S145CR010:ZI366,S145CR010021:II,"
    s = s & "S145CR010021:RUN,S145CR010022:II,S145CR010022:RUN,S145CR011:TIT407,S145CR011:TIT408,S145CR011:TIT409,S145CR011:TIT411,S145CR011:TIT412,"
    s = s & "S145CR011:TIT415,S145CR011:ZI416,S145CR011021:II,S145CR011021:RUN,S145CR011022:II,S145CR011022:RUN,S145CV010:II,S145CV010:II_PRO,"
    s = s & "S145CV010:M2_II,S145CV011:II,S145CV011:WIT490,S145CV01201:II,S145CV01202:II,S145CV01203:II,S145CV022:HSS503A,S145CV022:HSS503B,"
    s = s & "S145CV022:HSS503C,S145CV022:HSS503D,S145CV022:II,S145CV022:LSHH506,S145CV022:SIT501,S145FE010:SIT021,S145FE011:SIT041,S145FE012:SIT061,"
    s = s & "S145FE013:SIT081,S145FE014:SIT101,S145FE015:SIT121,S145GB005:RUN,S145GB006:RUN,S145GB007:RUN,S145GB008:RUN,S145GB009:RUN,"
    s = s & "S145GB010:RUN,S145SN005:II,S145SN005:TIT150A,S145SN005:TIT150B,S145SN005:TIT150C,S145SN005:TIT150D,S145SN005:TIT150E,S145SN005:VIT150A,"
    s = s & "S145SN005:VIT150B,S145SN005:VIT150C,S145SN005:VIT150D,S145SN005:VIT150E,S145SN006:II,S145SN006:TIT200A,S145SN006:TIT200B,S145SN006:TIT200C,"
    s = s & "S145SN006:TIT200D,S145SN006:TIT200E,S145SN006:VIT200A,S145SN006:VIT200B,S145SN006:VIT200C,S145SN006:VIT200D,S145SN006:VIT200E,S145SN007:II,"
    s = s & "S145SN007:TIT250A,S145SN007:TIT250B,S145SN007:TIT250C,S145SN007:TIT250D,S145SN007:TIT250E,S145SN007:VIT250A,S145SN007:VIT250B,S145SN007:VIT250C,"
    s = s & "S145SN007:VIT250D,S145SN007:VIT250E,S145SN008:II,S145SN008:TIT300A,S145SN008:TIT300B,S145SN008:TIT300C,S145SN008:TIT300D,S145SN008:TIT300E,"
    s = s & "S145SN008:VIT300A,S145SN008:VIT300B,S145SN008:VIT300C,S145SN008:VIT300D,S145SN008:VIT300E,S145SN009:TIT350A,S145SN009:TIT350B,S145SN009:TIT350C,"
    s = s & "S145SN009:TIT350D,S145SN009:TIT350E,S145SN009:VIT350A,S145SN009:VIT350B,S145SN009:VIT350C,S145SN009:VIT350D,S145SN009:VIT350E,S145SN010:TIT400A,"
    s = s & "S145SN010:TIT400B,S145SN010:TIT400C,S145SN010:TIT400D,S145SN010:TIT400E,S145SN010:VIT400A,S145SN010:VIT400B,S145SN010:VIT400C,S145SN010:VIT400D,"
    s = s & "S145SN010:VIT400E,S147:CV015_AI,S147CV013:II,S147CV014:II,S147CV023:C1,S147CV023:II,S147CV023:RUN,S147CV023POS_A:RUN,"
    s = s & "S147CV023POS_B:RUN,S147CV023POS_C:RUN,S150:AD00301_II,S150:AD00301_ST,S150:TIT122Q,S150:TIT122R,S150:TIT122S,S150:VIT122A,"
    s = s & "S150:VIT122B,S150:VIT122C,S150:VIT122D,S150:VIT122E,S150:VIT122F,S150:VIT122G,S150:VIT122H,S150:VIT122J,"
    s = s & "S150:VIT122K,S150:VIT122L,S150:VIT122M,S150:VIT122N,S150:VIT122O,S150:VIT122P,S150:VIT122Q,S150:VIT122R,"
    s = s & "S150:VIT122S,S150AD001:II,S150AD001:SV00102,S150AD001:TIT022A,S150AD001:TIT022B,S150AD001:TIT022C,S150AD001:TIT022D,S150AD001:TIT022E,"
    s = s & "S150AD001:TIT022F,S150AD001:TIT022G,S150AD001:TIT022H,S150AD001:TIT022J,S150AD001:TIT022K,S150AD001:TIT022L,S150AD001:TIT022M,S150AD001:TIT022N,"
    s = s & "S150AD001:TIT022O,S150AD001:TIT022P,S150AD001:VIT022A,S150AD001:VIT022B,S150AD001:VIT022C,S150AD001:VIT022D,S150AD001:VIT022E,S150AD001:VIT022F,"
    s = s & "S150AD001:VIT022G,S150AD001:VIT022H,S150AD001:VIT022J,S150AD001:VIT022K,S150AD001:VIT022L,S150AD001:VIT022M,S150AD001:VIT022N,S150AD001:VIT022O,"
    s = s & "S150AD001:VIT022P,S150AD002:II,S150AD002:SV00202,S150AD002:TIT072A,S150AD002:TIT072B,S150AD002:TIT072C,S150AD002:TIT072D,S150AD002:TIT072E,"
    s = s & "S150AD002:TIT072F,S150AD002:TIT072G,S150AD002:TIT072H,S150AD002:TIT072J,S150AD002:TIT072K,S150AD002:TIT072L,S150AD002:TIT072M,S150AD002:TIT072N,"
    s = s & "S150AD002:TIT072O,S150AD002:TIT072P,S150AD002:VIT072A,S150AD002:VIT072B,S150AD002:VIT072C,S150AD002:VIT072D,S150AD002:VIT072E,S150AD002:VIT072F,"
    s = s & "S150AD002:VIT072G,S150AD002:VIT072H,S150AD002:VIT072J,S150AD002:VIT072K,S150AD002:VIT072L,S150AD002:VIT072M,S150AD002:VIT072N,S150AD002:VIT072O,"
    s = s & "S150AD002:VIT072P,S150AD003:TIT122A,S150AD003:TIT122B,S150AD003:TIT122C,S150AD003:TIT122D,S150AD003:TIT122E,S150AD003:TIT122F,S150AD003:TIT122G,"
    s = s & "S150AD003:TIT122H,S150AD003:TIT122I,S150AD003:TIT122J,S150AD003:TIT122K,S150AD003:TIT122L,S150AD003:TIT122M,S150AD003:TIT122N,S150AD003:TIT122O,"
    s = s & "S150AD003:TIT122P,S150AD003:VIT122I,S150CV017:II,S150CV017:LSHH036,S150CV017:SIT032,S150CV017:SIT162,S150CV018:II,S150CV018:LSHH166,"
    s = s & "S150CV018:SIT162,S160CV019_M1:II,S160CV019_M2:II,S160CV019:NE1122_01,S160CV019:NE1122_02,S160CV019:NE1122_03,S160CV019:NE1122_04,S160CV019:TE1101_01,"
    s = s & "S160CV019:TE1101_02,S160CV019:TE1101_03,S160CV019:TE1101_04,S160CV019:TE1101_05,S160CV019:TE1101_06,S160CV019:TE1101_07,S160CV019:TE1101_08,S160CV019:TE1101_09,"
    s = s & "S160CV019:TE1101_10,S160CV019:TE1101_11,S160CV019:TE1101_12,S160CV019:TE1102_01,S160CV019:TE1102_02,S160CV019:TE1102_03,S160CV019:TE1102_04,S160CV019:TE1105_01,"
    s = s & "S160CV019:TE1105_02,S160CV019:TE1121_01,S160CV019:TE1121_02,S160CV019:TENSION,S160CV019:WE1116_01,S160CV019:WE1116_02,S160CV020_M1:II,S160CV020_M2:II,"
    s = s & "S160CV020_NE1326_01:M1,S160CV020_NE1326_02:M2,S160CV020_NE1326_03:R1,S160CV020_NE1326_04:R2,S160CV020_RED1:TE,S160CV020_RED2:TE,S160CV021_M1:II,S160CV021_M2:II,"
    s = s & "S160CV021:TE1401_01,S160CV021:TE1401_02,S160CV021:TE1401_03,S160CV021:TE1401_04,S160CV021:TE1401_05,S160CV021:TE1401_06,S160CV021:TE1403_01,S160CV021:TE1403_02,"
    s = s & "S160SE1405_00_V,S160TB02:Boguie1,S160TB02:Boguie10,S160TB02:Boguie11,S160TB02:Boguie12,S160TB02:Boguie13,S160TB02:Boguie14,S160TB02:Boguie15,"
    s = s & "S160TB02:Boguie16,S160TB02:Boguie2,S160TB02:Boguie3,S160TB02:Boguie4,S160TB02:Boguie5,S160TB02:Boguie6,S160TB02:Boguie7,S160TB02:Boguie8,"
    s = s & "S160TB02:Boguie9,S220:RC05_220TE2501_01_V,S220:RC05_220TE2501_02_V,S220:RC05_220TE2501_03_V,S220:RC05_220TE2501_04_V,S220:RC05_220TE2501_05_V,S220:RC05_220TE2501_06_V,S220:RC05_220TE2502_01_V,"
    s = s & "S220:RC05_220TE2502_02_V,S220:RC05_220TE2535_01_V,S220:RC05_220TE2535_02_V,S220:RC05_220TE2535_03_V,S220CV001_M1:II,S220CV001_M1:II_PROMM,S220CV001_M1:RUN,S220CV001_M2:II,"
    s = s & "S220CV001_M2:RUN,S220CV002_M1:II,S220CV002_M1:RUN,S220CV002_M2:II,S220CV002_M2:RUN,S220CV002_RED1:TE,S220CV002_RED2:TE,S220CV002:TORQ_ORUGA1,"
    s = s & "S220CV002:TORQ_ORUGA2,S220CV002:TORQ_ORUGA3,S220CV002:TORQ_ORUGA4,S220CV002:TORQ_ORUGA5,S220CV002:TORQ_ORUGA6,S220CV002:VIT_M1,S220CV002:VIT_M2,S220CV002:VIT_R1,"
    s = s & "S220CV002:VIT_R2,S220CV003_M1:II,S220CV003_M2:II,S220CV003_NE2122_01:M1,S220CV003_NE2122_02:M2,S220CV003_NE2122_03:M1,S220CV003_NE2122_04:M2,S220CV003_RED1:TE,"
    s = s & "S220CV003_RED2:TE,S220CV003_TE2101_01:M1,S220CV003_TE2101_02:M1,S220CV003_TE2101_03:M1,S220CV003_TE2101_04:M1,S220CV003_TE2101_05:M1,S220CV003_TE2101_06:M1,S220CV003_TE2101_07:M2,"
    s = s & "S220CV003_TE2101_08:M2,S220CV003_TE2101_09:M2,S220CV003_TE2101_10:M2,S220CV003_TE2101_11:M2,S220CV003_TE2101_12:M2,S220CV003:TENSION,S220CV005_M1:II,S220CV005_M1:RUN,"
    s = s & "S220CV005_NE2622_01:M1,S220CV005_NE2622_01:R1,S220CV005_RED1:TE,S220CV005_TE2601_01:M1,S220CV005_TE2601_02:M1,S220CV005_TE2601_03:M1,S220CV005_TE2601_04:M1,S220CV005_TE2601_05:M1,"
    s = s & "S220CV005_TE2601_06:M1,S220CV005:TENSION,S220CV005:WIT,S220CV005A_M1:II,S220CV005A_M2:II,S220CV005A_M3:II,S220CV005A_M4:II,S220CV005A:RUN,"
    s = s & "S220CV005A:TE2655_01,S220CV005A:TE2655_02,S220CV005A:TE2655_03,S220CV005A:TE2655_04,S220CV005A:TENSION,S220CV006_M1:II,S220CV006_M2:II,S220CV006_M3:II,"
    s = s & "S220CV006_M4:II,S220CV006:NE2723_01,S220CV006:NE2723_02,S220CV006:NE2723_03,S220CV006:NE2723_04,S220CV006:NE2819_01,S220CV006:NE2819_02,S220CV006:NE2819_03,"
    s = s & "S220CV006:NE2819_04,S220CV006:TE2705_01,S220CV006:TE2705_02,S220CV006:TE2805_01,S220CV006:TE2805_02,S220CV006:TENSION,S220CV007_M1:II,S220CV007_M1:RUN,"
    s = s & "S220CV007_M2:II,S220CV007_M2:RUN,S220CV007_RED1:TE,S220CV007_RED2:TE,S220CV008_M1:II,S220CV008_M1:RUN,S220CV008_M2:II,S220CV008_M2:RUN,"
    s = s & "S220CV008_RED1:TE,S220CV008_RED2:TE,S220ME002:220LAL2931_00_V,S220ME002:220LALL2931_00_V,S220ME002:220PSH2932_00_V,S220ME002:220TSH2930_00_V,S220ME002:M1_UMC_CURR_%,S220ME002:M1_UMC_CURR_AMP,"
    s = s & "S220ME002:TORQ_GIROPLUMA,S220ME002:TORQ_ORUGA1,S220ME002:TORQ_ORUGA2,S220ME002:TORQ_ORUGA3,S220RC001:220TE2519_01_V,S220RC001:II,S220RC001:SE2524_V_GPS,S220ROT:GPSY,"
    s = s & "S220ROT:RED_TA,S220ROT:RED_TDA,S220ROT:RED_TDB,S220ROT:RED_TDC,S220TB001:TORQ_ORUGA1,S220TB001:TORQ_ORUGA2,S220TB001:TORQ_ORUGA3,S220TB001:TORQ_ORUGA4,"
    s = s & "S220TE2505_02,S220TE2505_03,"
    TagsPlanta2 = Split(Left$(s, Len(s) - 1), ",")
End Function

' Tags de la pantalla Global Nave EW (sección Húmeda de la web, 10-12-2026): se suben siempre,
' sin tener que armar gráficos con ellos. Lista de la macro ListarTagsDisplay + corrientes de las bombas.
Private Function TagsNaveEW() As Variant
    Dim s As String
    s = s & "S500:IQI001_ACC,S500:IQI002_ACC,S500:IQI003_ACC,S500:IQI004_ACC,S500RECT01:II,S500RECT02:II,S500RECT03:II,S500RECT04:II,"
    s = s & "S400:FIT270,S400:FIT280,S400:TIT265,S500:FIT001,S500:FIT011,S500:FIT051,S500:FIT061,S500:FIT101,"
    s = s & "S500:FIT111,S500:FIT151,S500:FIT161,S500:TIT002A,S500:TIT002B,S500:TIT012A,S500:TIT012B,S500:TIT052A,"
    s = s & "S500:TIT052B,S500:TIT062A,S500:TIT062B,S500:TIT102A,S500:TIT102B,S500:TIT112A,S500:TIT112B,S500:TIT152A,"
    s = s & "S500:TIT152B,S500:TIT162A,S500:TIT162B,S400:FIT110,S400:FIT120,S400:FIT130,S400:PDIT072,S400:PIT080,"
    s = s & "S400:TIT052A,S400:TIT052B,S400:TIT052C,S400:TIT065,S400:TIT075,S400:TIT085,S400:TIT115,S400:TIT125,"
    s = s & "S400:TIT135,S400:TIT002,S400_TK:LIT202B_1,S400_TK:LIT202B_2,S400TK001:LIT202_R,S400TK004:LIT001,S400PP001:AI,S400PP001:RUN,S400PP002:AI,"
    s = s & "S400PP002:RUN,S400PP003:AI,S400PP003:RUN,S400PP004:AI,S400PP004:RUN,S400PP005:AI,S400PP005:RUN,S400PP006:AI,"
    s = s & "S400PP006:RUN,S400PP007014:AI,S400PP007014:RUN,S400PP008014:AI,S400PP008014:RUN,S400PP009001:AI,S400PP009001:RUN,S400PP011001:II,"
    s = s & "S400PP011001:RUN,S400PP011001:SP,S400PP011001:ST,S400PP012001:II,S400PP012001:RUN,S400PP012001:SP,S400PP012001:ST,S400PP013001:II,"
    s = s & "S400PP013001:RUN,S400PP013001:SP,S400PP013001:ST,S400PP014001:II,S400PP014001:RUN,S400PP014001:SP,S400PP014001:ST,LIMS:500AX001,"
    s = s & "LIMS:500AX003,LIMS:500AX004,LIMS:500AX005,LIMS:500AX007,LIMS:500AX008,"
    TagsNaveEW = Split(Left$(s, Len(s) - 1), ",")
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
    For Each t In TagsNaveEW()
        If Not d.Exists(CStr(t)) Then d.Add CStr(t), True
    Next t
    For Each t In TagsPlanta1()
        If Not d.Exists(CStr(t)) Then d.Add CStr(t), True
    Next t
    For Each t In TagsPlanta2()
        If Not d.Exists(CStr(t)) Then d.Add CStr(t), True
    Next t
    ' Los gráficos de los displays abiertos solo se leen si LEER_DISPLAYS = True
    If Not LEER_DISPLAYS Then
        listaTags = d.Keys
        Debug.Print "Tags a exportar (lista fija, " & d.Count & ")"
        ObtenerListaTags = listaTags
        Exit Function
    End If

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

' ------------------------------------------------------------
' Revisión: lista los tags de los gráficos de los displays abiertos (igual que antes los leía
' la exportación) y marca cuáles NO están en las listas fijas. Ejecutar con la pantalla de
' exportación abierta: ListarTagsGraficos. Escribe un .txt en Documentos (se abre en Excel).
' Si todos dicen "sí", se pueden borrar los gráficos sin perder datos.
' ------------------------------------------------------------
Public Sub ListarTagsGraficos()
    Dim graf As Object, fijos As Object, t As Variant, disp As Object, sym As Object
    Dim nDisp As Long, nFaltan As Long, ruta As String, f As Integer, k As Variant

    Set graf = CreateObject("Scripting.Dictionary"): graf.CompareMode = 1
    On Error Resume Next
    For Each disp In Application.Displays
        nDisp = nDisp + 1
        For Each sym In disp.Symbols
            AgregarTagsSimbolo sym, graf
        Next sym
    Next disp
    On Error GoTo 0
    If nDisp = 0 Or graf.Count = 0 Then
        For Each sym In ThisDisplay.Symbols
            AgregarTagsSimbolo sym, graf
        Next sym
    End If

    Set fijos = CreateObject("Scripting.Dictionary"): fijos.CompareMode = 1
    For Each t In TagsFijos(): If Not fijos.Exists(CStr(t)) Then fijos.Add CStr(t), True
    Next t
    For Each t In TagsNaveEW(): If Not fijos.Exists(CStr(t)) Then fijos.Add CStr(t), True
    Next t
    For Each t In TagsPlanta1(): If Not fijos.Exists(CStr(t)) Then fijos.Add CStr(t), True
    Next t
    For Each t In TagsPlanta2(): If Not fijos.Exists(CStr(t)) Then fijos.Add CStr(t), True
    Next t

    ruta = Environ$("USERPROFILE") & "\Documents"
    If Len(Dir$(ruta, vbDirectory)) = 0 Then ruta = Environ$("TEMP")
    ruta = ruta & "\tags_graficos_" & Format$(Now, "yyyymmdd_hhnnss") & ".txt"
    f = FreeFile
    Open ruta For Output As #f
    Print #f, "Tag" & vbTab & "En lista fija"
    For Each k In graf.Keys
        If fijos.Exists(CStr(k)) Then
            Print #f, k & vbTab & "sí"
        Else
            Print #f, k & vbTab & "NO"
            nFaltan = nFaltan + 1
            Debug.Print "Falta en la lista fija: " & k
        End If
    Next k
    Close #f
    MsgBox graf.Count & " tags en los gráficos; " & nFaltan & " no están en la lista fija." & vbCrLf & _
           "Lista fija: " & fijos.Count & " tags." & vbCrLf & "Archivo: " & ruta, vbInformation, "Tags de los gráficos"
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
    Set cadaCiclos = Nothing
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
    Dim n As Long, omitidos As Long, ok As Boolean, nTotal As Long, nDiferidos As Long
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
    nCiclo = nCiclo + 1
    ReDim nombres(0 To UBound(tags)): ReDim contenidos(0 To UBound(tags)): ReDim claves(0 To UBound(tags))

    For i = LBound(tags) To UBound(tags)
        tag = CStr(tags(i))
        ' Señales lentas (temperaturas, análisis, totalizadores...) no se leen en todos los ciclos.
        ' Un tag que aún no se ha enviado nunca se salta.
        If ultimoTs.Exists(tag) And (nCiclo Mod CiclosDe(tag)) <> 0 Then
            nDiferidos = nDiferidos + 1
            GoTo SiguienteTag
        End If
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
                ' Sin datos nuevos pero toca el aviso de los 10 min: basta el último tramo (incremental,
                ' con el último punto). Antes se mandaban las 12 h y el servidor las reprocesaba enteras.
                If ok Then
                    nombre = NombreArchivo(tag)
                    nombres(n) = nombre: contenidos(n) = contenido
                    claves(n) = tag & vbTab & clave & vbTab & CStr(CDbl(tsFin)) & vbTab & IIf(completo, "1", "0")
                    If completo Then nCompletos = nCompletos + 1
                    n = n + 1
                    ' Sube por bloques mientras lee: la web se actualiza durante el ciclo y el primer
                    ' ciclo (12 h de todos los tags) ya no deja 15-20 min sin datos
                    If n >= BLOQUE_SUBIDA Then
                        SubirEnParalelo nombres, contenidos, claves, n
                        nTotal = nTotal + n: n = 0
                    End If
                End If
            Else
                omitidos = omitidos + 1
            End If
        End If
        DoEvents
SiguienteTag:
    Next i

    If n > 0 Then SubirEnParalelo nombres, contenidos, claves, n
    nTotal = nTotal + n

    Debug.Print Format(Now, "dd-mm-yyyy hh:nn:ss") & "  ciclo: " & nTotal & " subidos (" & nCompletos & " completos), " & _
                omitidos & " sin cambios, " & nDiferidos & " para otro ciclo, " & Format(Timer - t0, "0.0") & " s"
    Exit Sub

ControlError:
    Debug.Print "ERROR en la descarga: " & Err.Number & " - " & Err.Description
    If Not bModoContinuo Then
        MsgBox "Error en la descarga de datos." & vbCrLf & "Código: " & Err.Number & vbCrLf & _
               "Detalle: " & Err.Description, vbCritical, "PI ProcessBook"
    End If
End Sub

' Cada cuántos ciclos se lee un tag:
'   1 = todos los ciclos: chancador primario (TagsFijos), corrientes, vibraciones y torques
'   3 = cada 3 ciclos: temperaturas, análisis LIMS, totalizadores, setpoints, horas y tonelajes
'   2 = el resto (estados RUN, niveles, flujos, presiones...)
Private Function CiclosDe(tag As String) As Long
    Dim t As String, suf As String, p As Long, f As Variant, c As Long
    If cadaCiclos Is Nothing Then
        Set cadaCiclos = CreateObject("Scripting.Dictionary")
        cadaCiclos.CompareMode = 1
        For Each f In TagsFijos()
            cadaCiclos(CStr(f)) = 1
        Next f
    End If
    If cadaCiclos.Exists(tag) Then CiclosDe = cadaCiclos(tag): Exit Function

    t = UCase$(tag)
    p = InStrRev(t, ":")
    If p = 0 Then p = InStrRev(t, "_")
    suf = Mid$(t, p + 1)
    If suf Like "II*" Or suf Like "AI*" Or suf Like "VIT*" Or InStr(t, "TORQ") > 0 Then
        c = 1
    ElseIf suf Like "TIT*" Or suf Like "TE*" Or t Like "LIMS:*" Or t Like "*_ACC" Or suf = "SP" _
        Or suf Like "HRS*" Or suf Like "TON*" Or suf Like "REND*" Or suf Like "TCURADO*" Then
        c = 3
    Else
        c = 2
    End If
    cadaCiclos(tag) = c
    CiclosDe = c
End Function

' Punto PI del tag. Primero en el servidor por defecto; si no está, en los otros servidores PI
' conocidos (los gráficos pueden traer tags de otro servidor, ej. "\\OTRO\140_CH2_L1:CR00201_AI").
' Se recuerda el servidor de cada tag; un tag que no está en ninguno se avisa una vez y se vuelve
' a buscar cada hora.
Private Function BuscarPunto(srv As PISDK.Server, tag As String) As PISDK.PIPoint
    Dim pt As PISDK.PIPoint, s As PISDK.Server
    If servidorDe Is Nothing Then Set servidorDe = CreateObject("Scripting.Dictionary")
    If noEncontrado Is Nothing Then Set noEncontrado = CreateObject("Scripting.Dictionary")
    If noEncontrado.Exists(tag) Then
        If DateDiff("n", noEncontrado(tag), Now) < 60 Then Exit Function
        noEncontrado.Remove tag
    End If
    On Error Resume Next
    If servidorDe.Exists(tag) Then
        Set pt = servidorDe(tag).PIPoints(tag)
        If Err.Number = 0 Then Set BuscarPunto = pt: Exit Function
        Err.Clear
    End If
    Set pt = Nothing
    Set pt = srv.PIPoints(tag)
    If Err.Number = 0 And Not pt Is Nothing Then
        Set servidorDe(tag) = srv: Set BuscarPunto = pt: Exit Function
    End If
    Err.Clear
    For Each s In PISDK.Servers
        If s.Name <> srv.Name Then
            Set pt = Nothing
            Set pt = s.PIPoints(tag)
            If Err.Number = 0 And Not pt Is Nothing Then
                Debug.Print "Tag " & tag & " encontrado en el servidor " & s.Name
                Set servidorDe(tag) = s: Set BuscarPunto = pt: Exit Function
            End If
            Err.Clear
        End If
    Next s
    On Error GoTo 0
    Debug.Print "Tag no encontrado en ningún servidor PI: " & tag
    noEncontrado(tag) = Now
End Function

' Lee los valores del tag y arma el TXT en formato PI. Devuelve False si el tag no existe.
' inicio: "*-12h" (completo) o la hora (Date) desde donde leer (incremental).
' tsFin: hora del último punto leído.
Private Function ArmarArchivo(srv As PISDK.Server, tag As String, ByVal inicio As Variant, ByRef contenido As String, _
                              ByRef clave As String, ByRef tsFin As Date) As Boolean
    Dim pt As PISDK.PIPoint, vals As PISDK.PIValues, v As PISDK.PIValue
    Dim lineas() As String, total As Long, i As Long

    tsFin = 0
    Set pt = BuscarPunto(srv, tag)
    If pt Is Nothing Then Exit Function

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
    ' (hasta ARCHIVOS_POR_ENVIO archivos y MAX_BYTES_ENVIO bytes por lote)
    desde = 0
    Do While desde < n
        Dim hasta As Long, bytes As Long
        hasta = desde: bytes = Len(contenidos(desde))
        Do While hasta + 1 < n And hasta + 1 - desde < ARCHIVOS_POR_ENVIO
            If bytes + Len(contenidos(hasta + 1)) > MAX_BYTES_ENVIO Then Exit Do
            hasta = hasta + 1: bytes = bytes + Len(contenidos(hasta))
        Loop
        ReDim indices(0 To hasta - desde)
        For k = 0 To UBound(indices): indices(k) = desde + k: Next k
        pendientes.Add indices
        desde = hasta + 1
    Loop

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


