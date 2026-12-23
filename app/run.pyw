import ctypes, os, sys
D = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, D)
os.chdir(D)
ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('RobloxTranslator')
import boot
boot.main()
