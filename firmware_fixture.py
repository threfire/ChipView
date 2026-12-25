"""为离线测试生成最小 ARM ELF、HEX 和 BIN。仅测试导入，永不连接探针。"""
from pathlib import Path
import shutil
import subprocess
import tempfile


def build_fixture():
    compiler = shutil.which('arm-none-eabi-gcc')
    if not compiler:
        return Path(__file__).resolve().parents[1] / 'MDK-ARM/Odom/Odom.axf'
    folder = Path(_temp.name)
    (folder/'fixture.ioc').write_text('Mcu.Name=STM32G484CET6\n', encoding='ascii')
    (folder/'fixture.c').write_text("""
typedef struct {float gyro_dps; float raw[14];} Sensor;
typedef struct {struct {float wheel_diameter_mm; float fields[38];} cfg;
                struct {float distance_mm;} state;} Odom;
volatile Sensor g_xv7011;
volatile Odom g_odom[2];
float g_odom_fusion, xv7011_gyro_deadband_dps;
unsigned xSchedulerRunning, uxCurrentNumberOfTasks, pxCurrentTCB, uxTopReadyPriority;
unsigned pxReadyTasksLists[20], xDelayedTaskList1[5], xDelayedTaskList2[5], xPendingReadyList[5];
unsigned xSuspendedTaskList[12], xTasksWaitingTermination[12];
void inner(void) { g_xv7011.gyro_dps = 0; }
void Reset_Handler(void) { inner(); for (;;) {} }
""" + ''.join(f'float g_test{i};\n' for i in range(110)), encoding='ascii')
    (folder/'fixture.ld').write_text("""
ENTRY(Reset_Handler)
SECTIONS {
 .text 0x08000000 : { LONG(0x20001000) LONG(Reset_Handler | 1) *(.text*) . = ALIGN(256); }
 .bss 0x20000000 (NOLOAD) : { *(.bss*) *(COMMON) }
}""", encoding='ascii')
    subprocess.run([compiler,'-mcpu=cortex-m4','-mthumb','-gdwarf-4','-O0','-nostdlib',
                    '-Tfixture.ld','fixture.c','-o','fixture.axf'], cwd=folder, check=True)
    for fmt,suffix in [('ihex','hex'),('binary','bin')]:
        subprocess.run([str(Path(compiler).with_name('arm-none-eabi-objcopy'+Path(compiler).suffix)),
                        '-O',fmt,'fixture.axf','fixture.'+suffix], cwd=folder,check=True)
    return folder/'fixture.axf'


_temp = tempfile.TemporaryDirectory(prefix='chipview-test-')
AXF = build_fixture()
