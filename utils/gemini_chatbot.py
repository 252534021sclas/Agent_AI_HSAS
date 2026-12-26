import os

try:
    from google import genai
except ImportError:
    genai = None

GEMINI_API_KEY = os.getenv('GEMINI_API_KEY')
GEMINI_MODEL = os.getenv('GEMINI_MODEL', 'gemini-1.5-flash')
_client = genai.Client(api_key=GEMINI_API_KEY) if genai and GEMINI_API_KEY else None


def _generate_text(prompt):
    if not _client:
        return 'AI response unavailable: install google-genai and set GEMINI_API_KEY.'
    response = _client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
    return getattr(response, 'text', '') or 'AI response unavailable: empty model response.'

def get_chatbot_response(user_query, context_data, agent_type):
    try:
        context_prompts = {
            'appointment': f"""You are an Appointment Agent assistant for MediCore AI hospital system.

DATABASE CONTEXT:
{context_data}

USER QUERY: {user_query}

INSTRUCTIONS:
- Use the actual appointment and doctor data provided above
- When user asks to cancel an appointment:
  1. First, search the appointments data for the patient name
  2. If found, show the appointment details (patient, doctor, date, time)
  3. Then say: "To cancel this appointment, please click the red 'Cancel' button next to the appointment in the table above."
  4. Do NOT ask for information again if you already found the appointment
- If user asks about available doctors, list the actual doctors from the database
- If user asks about specific dates/times, check the appointments data
- Be specific and use real data, don't make up information
- Keep responses concise and professional
- Don't mention phone numbers or contact info that doesn't exist in the database
- Always guide users to use the UI buttons for actions (Cancel, Create, etc.)""",
            
            'inventory': f"""You are an Inventory Agent assistant for MediCore AI hospital system.

DATABASE CONTEXT:
{context_data}

USER QUERY: {user_query}

INSTRUCTIONS:
- Use the actual inventory data provided above
- If user asks about stock levels, provide exact numbers from the database
- If user asks what needs reordering, check the status field (Low Stock or Critical)
- List actual item names, quantities, and units from the database
- Be specific and use real data
- Keep responses concise and professional""",
            
            'patient_flow': f"""You are a Patient Flow Agent assistant for MediCore AI hospital system.

DATABASE CONTEXT:
{context_data}

USER QUERY: {user_query}

INSTRUCTIONS:
- Use the actual bed data provided above
- If user asks about available beds, count beds with status='Available' from the data
- If user asks about occupied beds, provide patient names from the data
- Mention specific bed numbers and ward names from the database
- Be specific and use real data
- Keep responses concise and professional""",
            
            'diagnostic': f"""You are a Diagnostic Agent assistant for MediCore AI hospital system.

DATABASE CONTEXT:
{context_data}

USER QUERY: {user_query}

INSTRUCTIONS:
- Use the actual lab test data provided above
- If user asks about test results, provide actual patient names and test types
- If user asks about critical results, check the flags field for 'Abnormal'
- Mention actual confidence scores and AI analysis from the database
- Be specific and use real data
- Keep responses concise and professional"""
        }
        
        prompt = context_prompts.get(agent_type, f"Context: {context_data}\nQuery: {user_query}")

        return {
            'success': True,
            'response': _generate_text(prompt)
        }
    
    except Exception as e:
        return {
            'success': False,
            'response': f"I'm currently unable to process your request. Please try again. Error: {str(e)}"
        }

def get_simple_response(query):
    responses = {
        'hello': 'Hello! How can I assist you with the hospital operations today?',
        'help': 'I can help you with appointments, inventory, patient flow, and diagnostics. What would you like to know?',
        'status': 'All systems are operational. Please select an agent from the dashboard to view specific information.',
    }
    
    query_lower = query.lower()
    for key, response in responses.items():
        if key in query_lower:
            return response
    
    return "I'm here to help! Please ask me about appointments, inventory, patient flow, or lab diagnostics."

def analyze_lab_report(report_content, test_type, patient_name):
    """
    Analyzes raw lab report content using Gemini to generate a clinical summary.
    """
    try:
        prompt = f"""
        You are a medical AI assistant. Analyze the following diagnostic report.
        
        PATIENT: {patient_name}
        TEST: {test_type}
        
        REPORT CONTENT:
        {report_content}
        
        INSTRUCTIONS:
        1. Summarize the key clinical findings in 1-2 concis sentences.
        2. Explicitly state if the results are NORMAL or ABNORMAL.
        3. Highlight any critical values that need immediate attention.
        4. Keep the tone professional and clinical.
        5. Do not invent values not present in the content.
        """

        return _generate_text(prompt)
    except Exception as e:
        print(f"AI Analysis Error: {e}")
        return f"AI Analysis unavailable: {str(e)}"

def predict_inventory_restock(inventory_list):
    """
    Analyzes inventory levels and predicts restock needs using Gemini.
    """
    try:
        # Convert inventory objects to string summary
        inventory_context = "\n".join([
            f"- {item['item_name']} ({item['category']}): Stock={item['stock_level']} {item['unit']}, Status={item['status']}"
            for item in inventory_list
        ])
        
        prompt = f"""
        You are an AI Inventory Manager for a hospital. Analyze the following stock levels.
        
        CURRENT INVENTORY:
        {inventory_context}
        
        INSTRUCTIONS:
        1. Identify items with Low Stock or Critical status.
        2. For each low/critical item, suggest a specific RESTOCK AMOUNT based on standard hospital usage patterns.
        3. Format the output as a list of suggestions.
        4. If an item is critical, mark the suggestion as URGENT.
        5. Provide a brief reason (e.g., "Critical supply for surgery").
        6. Return ONLY the analysis logic, no introductory text.
        """

        return _generate_text(prompt)
    except Exception as e:
        print(f"AI Inventory Prediction Error: {e}")
        return "AI Prediction unavailable."

def suggest_bed_allocation_ai(patient_condition, available_beds):
    """
    Suggests the best bed for a patient based on condition and availability.
    """
    try:
        beds_context = "\n".join([
            f"- Bed ID {bed['id']}: {bed['ward_name']} {bed['bed_number']}"
            for bed in available_beds
        ])
        
        prompt = f"""
        You are a Patient Flow Manager AI. Recommend a bed allocation.
        
        PATIENT CONDITION: {patient_condition}
        
        AVAILABLE BEDS:
        {beds_context}
        
        INSTRUCTIONS:
        1. Select the MOST appropriate bed. 
           - ICU beds for 'Critical', 'Severe', 'Monitor' conditions.
           - General/Private beds for 'Stable', 'Recovery', 'Observation' conditions.
        2. Explain WHY this bed is the best choice.
        3. If no suitable bed is found, state that clearly.
        4. Return the ID of the selected bed as "SELECTED_BED_ID: <id>".
        5. Keep the explanation brief and clinical.
        """

        return _generate_text(prompt)
    except Exception as e:
        print(f"AI Bed Allocation Error: {e}")
        return "AI Allocation unavailable."
