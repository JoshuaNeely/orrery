%module residualTorque
%include "architecture/utilities/bskException.swg"
%default_bsk_exception();
%{
#include "residualTorque.h"
%}
%pythoncode %{
from Basilisk.architecture.swig_common_model import *
%}
%include "std_string.i"
%include "swig_eigen.i"
%include "swig_conly_data.i"
%import "sys_model.i"
%include "simulation/dynamics/_GeneralModuleFiles/dynamicEffector.h"
%include "residualTorque.h"
%pythoncode %{
import sys
protectAllClasses(sys.modules[__name__])
%}
